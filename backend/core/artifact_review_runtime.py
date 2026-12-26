"""Launch document review passes through the shared disposable-fork handles."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND
from core.fork_runtime import ForkHandle, cancel_fork, forget, handles
from core.artifact_review_capture import ReviewForkFailure, fork_ended
from plans import public
from prompts.artifact_review import instruction, requesting_task_block

logger = logging.getLogger(__name__)
_starting: set[str] = set()

# A backstop for a fork that stops making progress without exiting; past it
# the reviewer finishes the review.
REVIEW_WALL_SECONDS = 30 * 60


def _requesting_task(db, row) -> str | None:
    """The requesting task, read once through Plans at fork start.

    The fork cannot call plan_read, so it is given the task itself, named with the revision read.
    A failed read fails the fork start, which hands the review to the reviewer's plan task.
    """
    if not row["requesting_node_id"]:
        return None
    return requesting_task_block(public.intent_of(row["requesting_node_id"], db=db))


def _cold_request(request_id: str):
    """The review's request: its instruction and, for a cold start, the latest installed checkpoint plus the
    reviewer's sealed tail. Returns the row, the request and why it has no cold source ('' when it has one)."""
    from core.fork_render import fork_binary
    from core.fork_admission import build_cold_fork_admission
    from core.artifact_review_source import cold_source
    from infra.checkpoint_queries import current_installed
    from infra.database import get_db
    from llm.resolution import ModelUnavailableError, resolve_thread_target
    from subagents.codex_runtime_support import resolve_working_dir

    db = get_db()
    try:
        row = db.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
        if row is None or row["state"] != "forked":
            raise ReviewForkFailure("row_state")
        thread = db.execute("SELECT * FROM threads WHERE id=?", (row["reviewer_thread_id"],)).fetchone()
        artifact = db.execute("SELECT * FROM artifact_identities WHERE id=?", (row["artifact_id"],)).fetchone()
        if thread is None or artifact is None:
            raise ReviewForkFailure("thread_or_artifact")
        try:
            target = resolve_thread_target(str(thread["model"] or ""), thread_id=thread["id"], db=db)
        except ModelUnavailableError as error:
            raise ReviewForkFailure("target_unavailable") from error
        if not target.available:
            raise ReviewForkFailure("target_unavailable")
        from subagents.harness_tool_bridge import build_tool_registry

        text = instruction(row, artifact, _requesting_task(db, row))
        source, no_cold = cold_source(thread["id"], current_installed(thread["id"], db=db), target=target,
                                      instruction=text, db=db)
        request = build_cold_fork_admission(
            fork_id=row["fork_id"], thread_id=thread["id"], target=target, kind=ARTIFACT_REVIEW_KIND,
            instruction=text, source=source,
            working_dir=resolve_working_dir(thread["project_id"], db),
            reasoning_effort=thread["reasoning_effort"], binary=fork_binary(target, db),
            carried_tokens=0,
        )
        return row, replace(request, tool_registry=build_tool_registry(request.working_dir)), no_cold
    finally:
        db.close()


async def start(request_id: str) -> None:
    """Build the review's cold request, then register exactly one review pass; it starts from the
    reviewer's last send when an exact copy can be made (``core.fork_last_send``)."""
    # Reserve before yielding: concurrent repeats never render history again.
    if request_id in _starting:
        return
    _starting.add(request_id)
    try:
        if await asyncio.to_thread(_already_started, request_id):
            return
        from doceditor.review_fork_scope import ReviewNotForkable, require_forkable

        try:
            _row, request, no_cold = await asyncio.to_thread(_cold_request, request_id)
            await asyncio.to_thread(require_forkable, request_id)
        except ReviewNotForkable as refusal:
            # An unreadable document is handed back to the reviewer's own thread.
            await ARTIFACT_REVIEW_KIND.limit_or_failure_handler(
                request_id, reason=refusal.reason, state="handed_back",
            )
            return
        except Exception as error:
            await ARTIFACT_REVIEW_KIND.limit_or_failure_handler(request_id, error, reason=_build_reason(error))
            return
        if await asyncio.to_thread(fork_ended, request_id):
            return
        fork_id = request.fork_id
        cancel_event = asyncio.Event()
        task = asyncio.create_task(_run(request_id, request, cancel_event, no_cold))
        handles[fork_id] = ForkHandle(
            task, cancel_event, request.thread_id, kind=ARTIFACT_REVIEW_KIND, request=request,
        )
        task.add_done_callback(lambda done: forget(fork_id, done))
    finally:
        _starting.discard(request_id)


def _build_reason(error: Exception) -> str:
    """A failure building the request is internal, never a provider failure."""
    from core.artifact_review_capture import failure_reason

    reason = failure_reason(error)
    if reason.startswith("provider_error:"):
        return f"cold_request_build:{type(error).__name__}"
    return reason


def _already_started(request_id: str) -> bool:
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT state,fork_id FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
        return row is None or row["state"] != "forked" or row["fork_id"] in handles
    finally:
        db.close()


def cancel(fork_id: str) -> None:
    cancel_fork(fork_id)


def has_running_turn(db, thread_id: str) -> bool:
    """Whether the thread has a running turn: read by a review fork's cold start and a review's finish on retry."""
    return db.execute(
        "SELECT 1 FROM active_turns WHERE thread_id=? AND status='running' LIMIT 1", (thread_id,),
    ).fetchone() is not None


async def _run(request_id: str, request: Any, cancel_event: asyncio.Event, no_cold: str = "") -> None:
    expired = asyncio.Event()

    def expire() -> None:
        expired.set()
        cancel_event.set()

    timer = asyncio.get_running_loop().call_later(REVIEW_WALL_SECONDS, expire)
    try:
        await _review(request_id, request, cancel_event, no_cold)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if not expired.is_set() or (task is not None and task.cancelling()):
            raise
    finally:
        timer.cancel()
    if expired.is_set():
        await ARTIFACT_REVIEW_KIND.limit_or_failure_handler(
            request_id, reason="time_limit", state="handed_back",
        )


async def _review(request_id: str, request: Any, cancel_event: asyncio.Event, no_cold: str) -> None:
    try:
        # start() registers the handle before this first yield/state read, so a
        # withdrawal either appears here or signals the registered handle.
        if await asyncio.to_thread(fork_ended, request_id) or cancel_event.is_set():
            return
        from core import fork_last_send

        # The account comes first: the launch refuses a copy of another account's send.
        cold = await ARTIFACT_REVIEW_KIND.usage_binder(request)

        def started(mode: str, case: str = ""):
            if mode != "not_started":  # a cold copy has the page too; a second launch keeps the first's note
                from doceditor import side_run_notes
                from infra.db_async import run_in_db

                return run_in_db(side_run_notes.start_review_note, request_id)

        # A copy that doesn't fit fails the review back to its reviewer, as it always has.
        try:
            result = await fork_last_send.invoke(cold, cancel_event, ARTIFACT_REVIEW_KIND, started=started)
        except fork_last_send.NoColdStart as refused:
            # Fails back under the reason it had no cold start, as before; why no copy is logged only.
            logger.warning("artifact review request_id=%s no exact copy (%s) and no cold start (%s)",
                           request_id, refused.case, no_cold)
            raise ReviewForkFailure(no_cold) from refused
        if not cancel_event.is_set():
            await ARTIFACT_REVIEW_KIND.end_handler(request_id, result)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if not cancel_event.is_set():
            await ARTIFACT_REVIEW_KIND.limit_or_failure_handler(request_id, error)
        else:
            logger.warning("artifact review raised after cancel request_id=%s", request_id, exc_info=error)
