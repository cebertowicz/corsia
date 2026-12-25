"""Report an admission failure through the existing child terminal owners."""
from __future__ import annotations

import asyncio

from loguru import logger


def record_failed_child(db, thread_id, error, *, turn_id=None, message_ids=()):
    """Record a notice in the settlement transaction, isolating notice failures.

    A child whose next Turn is already claimed has not stopped, so its owner hears only of its own
    message the failed Turn lost; that next Turn's end is told on its own.
    """
    from automation.plan_liveness_terminal import successor_claimed
    from events.worker_starts import started_by
    from plans import public

    drives = []
    try:
        db.execute("SAVEPOINT failed_child_notice")
    except Exception:
        logger.exception("Failed to start child admission notice: thread_id={} turn_id={}", thread_id, turn_id)
        return (), False
    try:
        rule = started_by(db, thread_id)
        with public.collect_wake_recipients(db, drives):
            if successor_claimed(db, thread_id, turn_id):
                public.notify_ask_not_run(db, thread_id, turn_id=turn_id, error=str(error or ""))
            else:
                public.notify_turn_error(
                    db, thread_id, turn_id=turn_id, error=str(error or ""), message_ids=tuple(message_ids),
                )
        db.execute("RELEASE failed_child_notice")
        return tuple(drives), bool(rule and turn_id is not None)
    except Exception:
        db.execute("ROLLBACK TO failed_child_notice")
        db.execute("RELEASE failed_child_notice")
        logger.exception("Failed child admission notice: thread_id={} turn_id={}", thread_id, turn_id)
        return (), False


def failed_child_hook(error, *, message_ids=()):
    """The settlement hook that tells the owner of a child whose Turn failed to start."""
    def hook(db, thread_id, turn_id):
        return record_failed_child(db, thread_id, error, turn_id=turn_id, message_ids=message_ids)
    return hook


async def drive_failed_child(result):
    """Drive only committed recipients, without changing the settlement result."""
    drives, poke = result
    if not drives and not poke:
        return
    try:
        if poke:
            from automation import worker_runner

            worker_runner.poke()
        from plans import public

        await public.drive_threads(drives)
    except Exception:
        logger.exception("Failed to drive child admission notice")


async def settle_failed_batch(batch, error, *, notify=True):
    from core.turn_core import settle_turn_terminal, terminal_error_detail

    outcome = "cancelled" if isinstance(error, asyncio.CancelledError) else "error"
    detail = terminal_error_detail(error) or None
    hook = None
    if notify and outcome == "error":
        hook = failed_child_hook(detail, message_ids=tuple(item.message_id for item in batch.items))
    await settle_turn_terminal(batch.turn_id, outcome, detail, admission_failure_hook=hook)
