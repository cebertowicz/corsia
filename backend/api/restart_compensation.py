"""Compensation for acquired Settings restart ownership."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

logger = logging.getLogger(__name__)


def discard_prepared_release(corsia_script: Path, restart_env: dict[str, str]) -> None:
    """Ask the management script to remove one validated, unactivated build."""
    result = subprocess.run(
        [str(corsia_script), "discard-prepared"],
        capture_output=True, text=True, env=restart_env, timeout=30, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("prepared frontend cleanup failed")


async def await_preparation(task: asyncio.Task[None]) -> None:
    """Await one owned preparation worker before propagating caller cancellation."""
    pending_cancel: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            pending_cancel = pending_cancel or error
        except BaseException:
            break
    if pending_cancel is not None:
        if not task.cancelled():
            task.exception()
        raise pending_cancel
    task.result()


async def discard_stage_after_failed_attempt(discard: Callable[[], None]) -> None:
    """Discard the staged update after an attempt failed before its restart.

    Runs the discard as a shielded task, like the post-staging room check, so
    it finishes even while the caller is cancelled. Unlike the room check it
    never raises: every caller compensates and re-raises its own original
    error or cancellation right afterwards, so a discard failure is logged
    here and nothing replaces what the caller must raise.
    """
    cleanup = asyncio.create_task(asyncio.to_thread(discard))
    try:
        await await_preparation(cleanup)
    except asyncio.CancelledError:
        # Report the discard's own outcome; the cancellation decides nothing.
        if cleanup.cancelled() or not cleanup.done():
            logger.warning(
                "Could not finish discarding the prepared update after the failed attempt"
            )
        else:
            error = cleanup.exception()
            if error is not None:
                logger.error(
                    "Could not discard the prepared update after the failed attempt",
                    exc_info=error,
                )
            # A discard that succeeded needs no failure record: the stage is gone.
    except Exception:
        logger.exception(
            "Could not discard the prepared update after the failed attempt"
        )


def failure_detail(failure: BaseException) -> str | None:
    """Return durable update-log detail when a preparation failure wrote one."""
    log_path = getattr(failure, "update_log_path", None)
    return json.dumps({"log_path": str(log_path)}) if log_path else None


async def compensate_cancelled_acquire(
    acquired_ids: list[str],
    cancellation: asyncio.CancelledError,
) -> None:
    """Release committed ownership without replacing caller cancellation."""
    if not acquired_ids:
        return
    from automation.restart import abort_restart_control

    try:
        await abort_restart_control(
            acquired_ids[0],
            error="settings restart cancelled before launch",
            cancelled=True,
            failure_code="drain_cancelled",
        )
    except Exception as error:
        cancellation.add_note(f"Restart cancellation compensation failed: {error}")
    except asyncio.CancelledError:
        cancellation.add_note("Restart cancellation compensation was interrupted.")


async def compensate_preparation_failure(
    operation_id: str,
    failure: BaseException,
    *,
    failure_code: str | None = None,
    failure_detail: str | None = None,
) -> None:
    """Release the exact reservation without replacing its preparation failure."""
    from automation.restart import abort_restart_control

    try:
        released = await abort_restart_control(
            operation_id,
            error=str(getattr(failure, "detail", failure))[:500],
            failure_code=failure_code,
            failure_detail=failure_detail,
        )
    except asyncio.CancelledError:
        failure.add_note("Restart preparation compensation was interrupted.")
    except Exception as error:
        failure.add_note(f"Restart preparation compensation failed: {error}")
    else:
        if not released:
            failure.add_note("Restart preparation compensation lost exact ownership.")


async def issue_token_or_compensate(
    issue: Callable[[], Awaitable[str]],
    operation_id: str,
    acquired_ids: list[str],
    discard_stage: Callable[[], None],
) -> str:
    """Issue the lifecycle caller token, discarding the stage on any failure."""
    try:
        return await issue()
    except asyncio.CancelledError as error:
        await discard_stage_after_failed_attempt(discard_stage)
        await compensate_cancelled_acquire(acquired_ids, error)
        raise
    except BaseException as error:
        await discard_stage_after_failed_attempt(discard_stage)
        await compensate_preparation_failure(operation_id, error)
        raise


async def drain_or_compensate(
    drain: Callable[[Callable[[], Awaitable[None]] | None], Awaitable[None]],
    acquired_ids: list[str],
    before_abort: Callable[[], Awaitable[None]] | None,
) -> None:
    """Establish the drain, handing it the hook that discards the stage.

    The hook runs inside the drain while the operation is still held, so the
    discard lands before the abort releases it. Only cancellation is
    compensated here; the discard is the hook's job.
    """
    try:
        await drain(before_abort)
    except asyncio.CancelledError as error:
        await compensate_cancelled_acquire(acquired_ids, error)
        raise
