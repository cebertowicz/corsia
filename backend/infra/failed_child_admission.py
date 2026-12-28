"""Report an admission failure through the existing child terminal owners."""
from __future__ import annotations

import asyncio

from loguru import logger


def _runs_later(db, thread_id, turn_id, error) -> bool:
    """Whether a checkpoint refusal kept the Turn's input queued, where it runs again by itself.

    ``settle_checkpoint_refusal`` keeps an input only where something will run it. An account refusal
    also keeps it queued, but held: nothing runs it until the account changes, so its owner is told.
    Nor is this a head held for its account, model or locality: ``notify_turn_error`` words those.
    """
    from core.checkpoint_types import CheckpointUnavailable
    from plans import public

    if turn_id is None or not isinstance(error, CheckpointUnavailable):
        return False
    lost = db.execute(
        "SELECT 1 FROM messages WHERE active_turn_id=? AND delivery_state='failed' LIMIT 1", (turn_id,),
    ).fetchone()
    return lost is None and public.stalled_why(db, thread_id) is None


def record_failed_child(db, thread_id, error, *, turn_id=None, message_ids=()):
    """Record a notice in the settlement transaction, isolating notice failures.

    A child whose next Turn is already claimed has not stopped, so its owner hears only of its own
    message the failed Turn lost; that next Turn's end is told on its own. Nor has a child whose
    input a checkpoint refusal kept to run later. An account refusal is told by its bare reason, the one
    ``offer_account_head_notice`` uses, so the two are one episode and one notice.
    """
    from automation.plan_liveness_terminal import successor_claimed
    from connections.account_policy import AccountAdmissionError
    from events.worker_starts import started_by
    from plans import public

    drives = []
    detail = error.reason if isinstance(error, AccountAdmissionError) else str(error or "")
    try:
        db.execute("SAVEPOINT failed_child_notice")
    except Exception:
        logger.exception("Failed to start child admission notice: thread_id={} turn_id={}", thread_id, turn_id)
        return (), False
    try:
        rule = started_by(db, thread_id)
        with public.collect_wake_recipients(db, drives):
            if successor_claimed(db, thread_id, turn_id):
                public.notify_ask_not_run(db, thread_id, turn_id=turn_id, error=detail)
            elif not _runs_later(db, thread_id, turn_id, error):
                public.notify_turn_error(
                    db, thread_id, turn_id=turn_id, error=detail, message_ids=tuple(message_ids),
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
    """End the Turn whose start failed; the result says if something else had already ended it."""
    from core.turn_core import settle_turn_terminal, terminal_error_detail

    outcome = "cancelled" if isinstance(error, asyncio.CancelledError) else "error"
    detail = terminal_error_detail(error) or None
    hook = None
    if notify and outcome == "error":
        hook = failed_child_hook(detail, message_ids=tuple(item.message_id for item in batch.items))
    return await settle_turn_terminal(batch.turn_id, outcome, detail, admission_failure_hook=hook)


async def end_failed_start(batch, error, evidence) -> bool:
    """End the Turn of a start that raised; whether a Stop had ended it with nothing written."""
    from core.turn_core import TurnTerminalOwnershipError
    from infra.shutdown_claims import stopped_before_write
    from infra.thread_driver_types import TerminalResult

    unwritten = not (evidence.ambiguous or evidence.accepted)
    ended_first = isinstance(error, TurnTerminalOwnershipError)  # its own runtime found it already ended
    if not (evidence.turn_owned or isinstance(error, GeneratorExit)):  # discarded: startup recovery ends it
        result = await settle_failed_batch(batch, error, notify=unwritten)
        # A start that outlived its stopped Turn can fail on what came after it.
        ended_first = result is TerminalResult.CONFLICTING_TERMINAL
    ended_first = ended_first or (evidence.requeued and not isinstance(error, asyncio.CancelledError))
    return (unwritten and ended_first) or stopped_before_write(error, evidence)
