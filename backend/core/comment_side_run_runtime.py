"""Start, run and end one comment side run through the shared disposable-fork handles.

The page claim names the run (``doc_page_claims.fork_id``) and commits before ``start`` is
submitted (``doceditor.page_claims``). The run starts as an exact copy of what the agent last sent its
model, mid-turn or not, the same way a review fork starts (``core.fork_last_send``). It never starts cold:
when no exact copy can be made, or the copy is refused at launch, it doesn't start, and the page goes as
``doceditor.side_run_not_started`` says. Its clean end releases the claim with the re-read;
a failure releases it without one, or blocks the page at an account usage limit.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from dataclasses import replace
from typing import Any

from core.artifact_review_runtime import REVIEW_WALL_SECONDS
from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
from core.fork_failures import at_usage_limit
from core.fork_runtime import ForkHandle, forget, handles
from core import side_run_wrap_up

logger = logging.getLogger(__name__)
_starting: set[str] = set()
# Page and comment writes per running side run: the end's news row counts them, and the progress note
# lists each while main is on related work. A restart ends every side run, so memory is enough.
_steps: dict[str, Counter] = {}
_follow_ups: dict[str, list[tuple[str, str]]] = {}  # each follow-up's id and title, in the order added
# For the run's one end line: when it started, and what its provider calls measured.
_started: dict[str, float] = {}
_spend: dict[str, Counter] = {}
# How the run started: warm (an exact copy) or not at all, and the case that stopped it.
_start_mode: dict[str, str] = {}
_start_case: dict[str, str] = {}

# The review wall, the same limit: past it the run stops and its page goes back as after any failure.
SIDE_RUN_WALL_SECONDS = REVIEW_WALL_SECONDS


class SideRunNotStartable(RuntimeError):
    """The claim or its page is gone, or the agent's model can't start a run."""


def _request(fork_id: str):
    """The run's request: the side run's instruction, with no cold source, so it starts only from the
    agent's exact copy."""
    from core.fork_admission import build_cold_fork_admission
    from core.fork_render import fork_binary
    from infra.database import get_db
    from llm.resolution import ModelUnavailableError, resolve_thread_target
    from subagents.harness_tool_bridge import build_tool_registry

    db = get_db()
    try:
        instruction, thread_id, working_dir = _instruction(db, fork_id)
        thread = db.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
        if thread is None:
            raise SideRunNotStartable("thread")
        try:
            target = resolve_thread_target(str(thread["model"] or ""), thread_id=thread_id, db=db)
        except ModelUnavailableError as error:
            raise SideRunNotStartable("target_unavailable") from error
        if not target.available:
            raise SideRunNotStartable("target_unavailable")
        request = build_cold_fork_admission(
            fork_id=fork_id, thread_id=thread_id, target=target, kind=COMMENT_SIDE_RUN_KIND,
            instruction=instruction, source=None, working_dir=working_dir,
            reasoning_effort=thread["reasoning_effort"], binary=fork_binary(target, db), carried_tokens=0,
        )
        return replace(request, tool_registry=build_tool_registry(request.working_dir))
    finally:
        db.close()


def _instruction(db, fork_id: str) -> tuple[str, str, str]:
    """The page's instruction, the agent's thread and its tools' working folder; raises once the claim is gone."""
    from doceditor import feedback_answered
    from doceditor.side_run_scope import page_key, page_label, page_of, working_dir_of
    from plans import public
    from prompts.comment_side_run import instruction

    page = page_of(db, fork_id)
    if page is None:
        raise SideRunNotStartable("claim_gone")
    working_dir = working_dir_of(db, str(page["thread_id"]))
    node = public.get_node(str(page["node_id"]), db=db)
    comments, edits = feedback_answered.unanswered(db, node.id), feedback_answered.unchecked_edits(db, node.id)
    key, value = page_key(page, working_dir)
    text = instruction(
        page=page_label(page, working_dir), key=key, value=value, task=node.title, node_id=node.id,
        plan_id=node.plan_id, revision=node.revision, description=str(node.description or ""),
        open_lines=public.owed_lines(db, comments, edits) if comments or edits else "",
    )
    return text, str(page["thread_id"]), working_dir


def _already_started(fork_id: str) -> bool:
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT 1 FROM doc_page_claims WHERE fork_id=? AND holder='fork'", (fork_id,)).fetchone()
        return row is None or fork_id in handles
    finally:
        db.close()


async def start(fork_id: str) -> None:
    """Register exactly one run for a committed side-run claim; a run that can't start lets the page go."""
    if fork_id in _starting:
        return
    _starting.add(fork_id)
    try:
        if await asyncio.to_thread(_already_started, fork_id):
            return
        try:
            request = await asyncio.to_thread(_request, fork_id)
        except Exception as error:
            _start_mode[fork_id] = "not_started"
            _start_case[fork_id] = error.args[0] if isinstance(error, SideRunNotStartable) else type(error).__name__
            await failed(fork_id, error)
            return
        cancel_event = asyncio.Event()
        _steps[fork_id] = Counter()
        _started[fork_id] = time.monotonic()
        task = asyncio.create_task(_run(fork_id, request, cancel_event))
        handles[fork_id] = ForkHandle(task, cancel_event, request.thread_id, kind=COMMENT_SIDE_RUN_KIND,
                                      request=request)
        task.add_done_callback(lambda done: forget(fork_id, done))
    finally:
        _starting.discard(fork_id)


async def _run(fork_id: str, request: Any, cancel_event: asyncio.Event) -> None:
    expired = asyncio.Event()

    def expire() -> None:
        expired.set()
        cancel_event.set()

    timer = asyncio.get_running_loop().call_later(SIDE_RUN_WALL_SECONDS, expire)
    try:
        await _side_run(fork_id, request, cancel_event)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if not expired.is_set() or (task is not None and task.cancelling()):
            raise
    finally:
        timer.cancel()
    if expired.is_set():
        await failed(fork_id, None)


async def _side_run(fork_id: str, request: Any, cancel_event: asyncio.Event) -> None:
    try:
        request = await COMMENT_SIDE_RUN_KIND.usage_binder(request)
        result = await _invoke(fork_id, request, cancel_event)
        if not cancel_event.is_set():
            await COMMENT_SIDE_RUN_KIND.end_handler(fork_id, result)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if not cancel_event.is_set():
            await COMMENT_SIDE_RUN_KIND.limit_or_failure_handler(fork_id, error)
        else:
            logger.warning("comment side run raised after cancel fork_id=%s", fork_id, exc_info=error)


async def _invoke(fork_id: str, request: Any, cancel_event: asyncio.Event):
    """Run from the agent's last send, never cold: no exact copy, or one refused at launch, is ``NoColdStart``."""
    from core import fork_last_send
    from core.fork_types import WarmForkUnusable
    from doceditor import side_run_notes
    from infra.db_async import run_in_db

    def started(mode: str, case: str = ""):
        _start_mode[fork_id] = mode
        _start_case[fork_id] = case
        if mode == "warm":
            return run_in_db(side_run_notes.start_comment_note, fork_id)

    try:
        return await fork_last_send.invoke(request, cancel_event, COMMENT_SIDE_RUN_KIND, started=started)
    except WarmForkUnusable as refusal:  # every refusal of a copy comes before the run starts
        started("not_started", str(refusal.reason))
        raise fork_last_send.NoColdStart(str(refusal.reason)) from refusal


async def record_step(fork_id: str, tool: str, arguments: dict[str, Any]) -> None:
    """Count one page or comment write the run made, and tell main if it is on related work; a follow-up
    added to the page's task is kept for the run's end, which lists them for main's next break.

    The write has already succeeded, so a failure to tell main is logged, never returned to the run.
    """
    from doceditor.side_run_progress import step_line

    _steps.setdefault(fork_id, Counter())[tool] += 1
    if tool == "add_follow_up":
        _follow_ups.setdefault(fork_id, []).append((arguments["id"], arguments["title"]))
    line = step_line(tool, arguments)
    if line is None:
        return
    try:
        await _drive(await _in_db(_progress, fork_id, line))
    except Exception:
        logger.exception("side run progress note failed fork_id=%s", fork_id)


def _progress(fork_id: str, line: str) -> list[str]:
    """Add the step to main's note; a new wake (not one merged while unread) is driven after commit."""
    from doceditor import side_run_progress
    from infra.database import get_db, write_transaction
    from plans import public

    db = get_db()
    try:
        woken: list[str] = []
        with write_transaction(db, scope="comment_side_run_progress") as connection:
            with public.collect_wake_recipients(connection, woken):
                side_run_progress.on_step(connection, fork_id, line)
        return woken
    finally:
        db.close()


def _writes(fork_id: str) -> int:
    steps = _steps.get(fork_id) or Counter()
    return steps["edit_file"] + steps["multi_edit"]


async def ended(fork_id: str, result=None) -> None:
    """The run's clean end: release the page with the re-read, and drive whoever that woke."""
    from prompts.comment_side_run import note_from

    note = note_from(str(getattr(result, "raw_body", "") or ""))
    writes = _writes(fork_id)
    woken = await _in_db(_release, fork_id, note, writes)
    _forget(fork_id)
    await _drive(woken)


async def failed(fork_id: str, error=None) -> None:
    """A run that failed or couldn't start: let the page go without a re-read, or block it at a limit; one
    with no exact copy to start from goes as ``doceditor.side_run_not_started`` says."""
    from core.fork_last_send import NoColdStart

    at_limit, no_copy = at_usage_limit(error), isinstance(error, NoColdStart)
    if isinstance(error, NoColdStart):
        logger.warning("comment side run fork_id=%s can't start, no exact copy: %s", fork_id, error.case)
    elif error is None or at_limit:
        logger.warning("comment side run ended fork_id=%s at_limit=%s", fork_id, at_limit)
    else:
        logger.error("comment side run failed fork_id=%s", fork_id, exc_info=error)
    how = ("not_started" if no_copy or _start_mode.get(fork_id) in (None, "not_started")
           else "usage_limit" if at_limit else "out_of_time" if error is None else "failed")
    outcome = "usage_limit" if at_limit else "wall" if error is None else "failed"
    woken = await _in_db(_fail, fork_id, at_limit, outcome, no_copy=no_copy, how=how)
    _forget(fork_id)
    await _drive(woken)


def _forget(fork_id: str) -> None:
    for kept in (_steps, _follow_ups, _started, _spend, _start_mode, _start_case):
        kept.pop(fork_id, None)
    side_run_wrap_up.clear(fork_id)


def _log_end(db, fork_id: str, outcome: str) -> None:
    """One INFO line per side run, read before its end changes what it was given: how it ended, whether a
    person's or only agents' items started it, whether it started (``start_case``: the case that stopped it),
    how long it ran, how many
    items it was given, and its spend as recorded on the agent (not the page task), cache reads and writes
    included. cost_usd is - when no call recorded a cost (a
    subscription seat), and 0.000000 only when calls recorded a zero (a local model)."""
    batches = db.execute("SELECT author_kind, item_count FROM doc_feedback_batches WHERE given_run=?",
                         (fork_id,)).fetchall()
    started, spend = _started.get(fork_id), _spend.get(fork_id) or Counter()
    logger.info(
        "comment side run end fork_id=%s outcome=%s trigger=%s start=%s start_case=%s seconds=%s "
        "items=%d tokens_in=%d tokens_out=%d tokens_cached=%d tokens_cache_write=%d calls=%d cost_usd=%s",
        fork_id, outcome, "person" if any(row["author_kind"] == "user" for row in batches) else "agent",
        _start_mode.get(fork_id, "-"), _start_case.get(fork_id) or "-",
        "-" if started is None else round(time.monotonic() - started), sum(int(row["item_count"]) for row in batches),
        *(spend[key] for key in _TOKEN_KEYS), spend["calls"],
        f"{spend['cost_micro_usd'] / 1_000_000:.6f}" if spend["costed"] else "-",
    )


# The four disjoint token buckets a call reports (core.measurement_token_contract.TOKEN_BUCKETS), in end-line order.
_TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "cache_read_tokens", "cache_creation_tokens")


def add_spend(fork_id: str, measured: dict) -> None:
    """Count one call's measured spend toward its side run's end line."""
    spend = _spend.setdefault(fork_id, Counter())
    spend["calls"] += 1
    for key in _TOKEN_KEYS:
        spend[key] += int(measured.get(key) or 0)
    if measured.get("cost_usd") is not None:
        spend["costed"] += 1
        spend["cost_micro_usd"] += round(float(measured["cost_usd"]) * 1_000_000)


def _release(fork_id: str, note: str | None, writes: int) -> list[str]:
    from doceditor import page_claims
    from infra.database import get_db, write_transaction
    from plans import public

    db = get_db()
    try:
        _log_end(db, fork_id, "clean")
        woken: list[str] = []
        with write_transaction(db, scope="comment_side_run_release") as connection:
            with public.collect_wake_recipients(connection, woken):
                page_claims.release_side_run(connection, fork_id, note=note, writes=writes,
                                             follow_ups=_follow_ups.get(fork_id, []), settle=True,
                                             wrapped_up=side_run_wrap_up.is_done(fork_id))
        return woken
    finally:
        db.close()


def _fail(fork_id: str, at_limit: bool, outcome: str, *, no_copy: bool = False, how: str | None = None) -> list[str]:
    from doceditor import page_claims
    from infra.database import get_db, write_transaction
    from plans import public

    db = get_db()
    try:
        _log_end(db, fork_id, outcome)
        woken: list[str] = []
        with write_transaction(db, scope="comment_side_run_fail") as connection:
            with public.collect_wake_recipients(connection, woken):
                page_claims.fail_side_run(connection, fork_id, at_limit=at_limit, no_copy=no_copy,
                                          how=how or outcome, follow_ups=_follow_ups.get(fork_id, []),
                                          wrapped_up=side_run_wrap_up.is_done(fork_id))
        return woken
    finally:
        db.close()


async def _in_db(function, *args, **kwargs):
    from infra.db_async import run_in_db

    return await run_in_db(function, *args, **kwargs)


async def _drive(threads: list[str]) -> None:
    if threads:
        from plans import public

        await public.drive_threads(threads)


async def bind_usage(request):
    """Record the run's spend on the agent's thread the way a review's is (no plan binding yet)."""
    from core import fork_usage
    from infra.fork_usage import record_fork_call
    from infra.time import utc_now_iso
    from infra.turn_usage_receipts import PLAN_FIELDS

    async def unattributed(_request, _account_id):
        return dict.fromkeys(PLAN_FIELDS), ()

    async def record_call(request, account_id, call_key, model, measured):
        inserted = await _in_db(record_fork_call, request.fork_id, request.thread_id, call_key, model, measured,
                                vendor_account_id=account_id, now_iso=utc_now_iso(), source="comment_side_run")
        if inserted:  # count what the ledger kept, so a repeated report counts once on the end line too
            add_spend(request.fork_id, measured)
        return inserted

    return await fork_usage.bind_usage(
        request, source="comment_side_run", freeze_binding=unattributed, record_call=record_call,
    )


def startup_side_runs() -> list[str]:
    """Every side-run claim: none survives a restart."""
    from infra.database import get_db

    db = get_db()
    try:
        return [str(row[0]) for row in db.execute(
            "SELECT fork_id FROM doc_page_claims WHERE holder='fork' ORDER BY claimed_at, node_id")]
    finally:
        db.close()


async def reconcile_startup_side_runs() -> list[str]:
    """No side run survives a restart: let go of every side run's page at startup without a re-read;
    its items stay open on the task for the agent's next break, and the reconcile starts no
    run itself."""
    fork_ids = await _in_db(startup_side_runs)
    for fork_id in fork_ids:
        await _in_db(_fail, fork_id, False, "interrupted")
    return fork_ids
