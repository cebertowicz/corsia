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
    """Freeze the latest installed checkpoint plus the reviewer's sealed tail."""
    from core.checkpoint_render import render_prior_checkpoint
    from core.fork_render import fork_binary
    from core.fork_admission import build_cold_fork_admission
    from core.fork_types import ColdForkSource
    from core.artifact_review_source import bounded_review_history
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
        previous = current_installed(thread["id"], db=db)
        projection = bounded_review_history(thread["id"], previous, db=db)
        boundary = projection.sealed_boundary
        if boundary is None:
            raise ReviewForkFailure("no_sealed_boundary")
        from subagents.harness_tool_bridge import build_tool_registry

        protected = ({"role": "user", "content": render_prior_checkpoint(previous)},) if previous else ()
        request = build_cold_fork_admission(
            fork_id=row["fork_id"], thread_id=thread["id"], target=target, kind=ARTIFACT_REVIEW_KIND,
            instruction=instruction(row, artifact, _requesting_task(db, row)),
            source=ColdForkSource(projection, protected),
            working_dir=resolve_working_dir(thread["project_id"], db),
            reasoning_effort=thread["reasoning_effort"], binary=fork_binary(target, db),
            carried_tokens=0,
        )
        return row, replace(request, tool_registry=build_tool_registry(request.working_dir))
    finally:
        db.close()


async def start(request_id: str) -> None:
    """Freeze after any active checkpoint, then register exactly one review pass."""
    # Reserve before yielding: concurrent repeats never render history again.
    if request_id in _starting:
        return
    _starting.add(request_id)
    try:
        if await asyncio.to_thread(_already_started, request_id):
            return
        from doceditor.review_fork_scope import ReviewNotForkable, require_forkable

        try:
            _row, request = await asyncio.to_thread(_cold_request, request_id)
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
        task = asyncio.create_task(_run(request_id, request, cancel_event))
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


async def _source(request):
    from core.fork_render import capture_warm_fork_source
    from infra.database import get_db

    def cold_only():
        db = get_db()
        try:
            if has_running_turn(db, request.thread_id):
                return True
            # The warm source is the reviewer's live session on the thread's bound account;
            # a review that rolled over to another account starts cold instead.
            if request.vendor_account_id is None:
                return False
            from connections.account_policy import thread_binding

            binding = thread_binding(request.thread_id, request.target.harness, db=db)
            return binding is not None and str(binding["account_id"]) != request.vendor_account_id
        finally:
            db.close()

    if await asyncio.to_thread(cold_only):
        return request
    source = await capture_warm_fork_source(
        request.thread_id, request.cold_source.projection.sealed_boundary, target=request.target,
        binary=request.binary, reasoning_effort=request.reasoning_effort,
    )
    if source is None:
        return request
    if request.target.harness == "claude-code" and not source.invocation.mcp_config:
        return request
    warm = replace(request, warm_source=source)
    if request.target.harness == "native":
        from core.fork_native import warm_input_fits

        if not await warm_input_fits(warm, kind=ARTIFACT_REVIEW_KIND):
            return request
    return warm


async def _run(request_id: str, request: Any, cancel_event: asyncio.Event) -> None:
    expired = asyncio.Event()

    def expire() -> None:
        expired.set()
        cancel_event.set()

    timer = asyncio.get_running_loop().call_later(REVIEW_WALL_SECONDS, expire)
    try:
        await _review(request_id, request, cancel_event)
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


async def _review(request_id: str, request: Any, cancel_event: asyncio.Event) -> None:
    building = False
    try:
        # start() registers the handle before this first yield/state read, so a
        # withdrawal either appears here or signals the registered handle.
        if await asyncio.to_thread(fork_ended, request_id) or cancel_event.is_set():
            return
        from core.checkpoint_runtime import await_checkpoint
        from infra.checkpoint_queries import active_for_thread

        active = await asyncio.to_thread(active_for_thread, request.thread_id)
        if active is not None:
            from core.fork_native_tools import await_or_cancel

            await await_or_cancel(await_checkpoint(active.id), cancel_event)
            building = True
            _row, request = await asyncio.to_thread(_cold_request, request_id)
            building = False
        # The account comes first: whether the warm source is usable depends on it.
        request = await _source(await ARTIFACT_REVIEW_KIND.usage_binder(request))
        from core.fork_runtime import invoke_fork

        result = await invoke_fork(request, cancel_event, kind=ARTIFACT_REVIEW_KIND)
        if not cancel_event.is_set():
            await ARTIFACT_REVIEW_KIND.end_handler(request_id, result)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if not cancel_event.is_set():
            reason = _build_reason(error) if building else None
            await ARTIFACT_REVIEW_KIND.limit_or_failure_handler(request_id, error, reason=reason)
        else:
            logger.warning("artifact review raised after cancel request_id=%s", request_id, exc_info=error)
