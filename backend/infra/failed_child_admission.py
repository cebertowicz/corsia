"""Report an admission failure through the existing child terminal owners."""
from __future__ import annotations

import asyncio

from loguru import logger

from infra.database import is_lock_refusal, write_transaction
from infra.db_async import run_in_db
from infra.lock_retry import LockRefused, retry_until_committed


async def settle_failed_batch(batch, error, *, notify=True):
    from core.turn_core import settle_turn_terminal, terminal_error_detail
    from infra.thread_driver_types import TerminalResult

    outcome = "cancelled" if isinstance(error, asyncio.CancelledError) else "error"
    detail = terminal_error_detail(error) or None
    result = await settle_turn_terminal(batch.turn_id, outcome, detail)
    if notify and outcome == "error" and result is TerminalResult.APPLIED:
        await offer_failed_child_notice(batch.thread_id, detail, turn_id=batch.turn_id,
                                        message_ids=tuple(item.message_id for item in batch.items))


def _record(thread_id, error, turn_id, message_ids):
    from events.worker_starts import started_by
    from plans import public

    drives = []
    try:
        with write_transaction(None, scope="failed_child_admission") as db:
            rule = started_by(db, thread_id)
            with public.collect_wake_recipients(db, drives):
                public.notify_turn_error(
                    db, thread_id, turn_id=turn_id, error=error, message_ids=message_ids,
                )
            terminal = turn_id is not None and db.execute(
                "SELECT 1 FROM active_turns WHERE id=? AND thread_id=? AND status='error'",
                (turn_id, thread_id),
            ).fetchone() is not None
        return tuple(drives), bool(rule and terminal)
    except Exception as exc:
        if is_lock_refusal(exc):
            return LockRefused(exc)
        raise


async def offer_failed_child_notice(thread_id, error, *, turn_id=None, message_ids=()):
    """Keep a notice failure from changing the settlement it reports."""
    try:
        await notify_failed_child(thread_id, error, turn_id=turn_id, message_ids=message_ids)
    except Exception:
        logger.exception("Failed child admission notice: thread_id={} turn_id={}", thread_id, turn_id)


async def notify_failed_child(thread_id, error, *, turn_id=None, message_ids=()):
    """Report a committed failure without scheduling liveness for the child."""
    drives, poke = await retry_until_committed(
        lambda: run_in_db(_record, thread_id, str(error or ""), turn_id, tuple(message_ids)),
        subject=f"failed child admission {thread_id}",
    )
    if poke:
        from automation import worker_runner

        worker_runner.poke()
    from plans import public

    await public.drive_threads(drives)
