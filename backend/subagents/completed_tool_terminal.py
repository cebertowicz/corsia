"""Stateless terminal helpers for results retained after an effect completed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from infra.database import is_lock_refusal
from infra.db_async import run_in_db
from infra.lock_retry import LockRefused, retry_until_committed
from tools.recorded_call import CompletedToolFailure

_T = TypeVar("_T")


async def save_before_terminal(turn_id: str, save: Callable[[], Awaitable[_T]]) -> _T:
    """Commit one tool-result save a Turn's end waits for, however long the lock refuses it.

    The terminal write that follows is retried the same way. A save that gave up instead would
    stop the settlement before that write and leave the Turn running, its process gone (#3658).
    ``save`` is one transaction and its last step, so a refused one wrote nothing.
    """
    async def attempt() -> _T | LockRefused:
        try:
            return await save()
        except Exception as refused:
            if is_lock_refusal(refused):
                return LockRefused(refused)
            raise

    return await retry_until_committed(attempt, subject=f"a tool result of turn {turn_id}")


async def save_stand_in(
    turn_id: str, save: Callable[[], Awaitable[object]], *, ends_turn: bool,
) -> bool:
    """Save a stand-in for a missing tool result; False when the call's real result is there.

    ``ends_turn`` waits out a refusing lock (``save_before_terminal``). A Turn that is still
    running tries once instead: its owner holds the event lock a Stop or a steer needs.
    """
    from core.tool_result_delivery import ToolCallAlreadyAnswered

    try:
        await (save_before_terminal(turn_id, save) if ends_turn else save())
    except ToolCallAlreadyAnswered:
        return False
    return True


def exit_detail(
    error: str | BaseException,
    code: int | None,
    process_name: str,
    boundary_violated: bool,
) -> str:
    """Return only safe process detail; retained result bytes stay typed."""
    raw_detail = str(error) if isinstance(error, BaseException) else error
    detail = (raw_detail or "").strip() or (
        f"{process_name} exited with code {code} before the turn terminal."
    )
    return f"{process_name} capability boundary violated" if boundary_violated else detail


def retained_error(error: str | BaseException, detail: str) -> str | BaseException:
    """Keep a completed-result failure typed for the existing terminal owner."""
    return error if isinstance(error, CompletedToolFailure) else detail


async def persist_completed_terminal_results(
    turn_id: str,
    error: str | BaseException,
    *,
    db=None,
) -> tuple[object, ...]:
    """Persist retained bytes through the existing exact-Turn writer."""
    if not isinstance(error, CompletedToolFailure):
        return ()
    from infra.completed_tool_results import persist_completed_tool_results

    if db is not None:
        return persist_completed_tool_results(turn_id, error, db=db)
    return await save_before_terminal(
        turn_id, lambda: run_in_db(persist_completed_tool_results, turn_id, error),
    )


async def settle_codex_results(
    thread_id: str,
    live,
    identity,
    error: str | BaseException | None,
    bcast,
    db=None,
) -> None:
    """Persist and settle retained Codex results before generic tool debt."""
    if not isinstance(error, CompletedToolFailure):
        return
    completed = await persist_completed_terminal_results(identity.turn_id, error, db=db)
    from subagents.codex_runtime_events import settle_committed_tool_result

    for canonical in completed:
        await settle_committed_tool_result(
            live=live,
            thread_id=thread_id,
            identity=identity,
            canonical=canonical,
            bcast=bcast,
        )
