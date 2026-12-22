"""What a process shutdown does with a Turn holding input that never reached a provider.

A shutdown cancels the tasks that drive Turns. Ending such a Turn ``cancelled`` would
end its input with it, and no later startup would drive that message (#4406). So the
Turn is left running and its input queued, as a crash at the same moment leaves them:
``recover_threads`` ends the Turn at the next startup and claims the input again.
A person's Stop commits its own terminal (``ws.stop_control``) and still ends both.
"""

from __future__ import annotations

import asyncio

from core.stop_causes import PlanLimitStop
from infra.app_loop import shutting_down
from infra.database import get_db
from infra.provider_write_evidence import ProviderWriteEvidence
from infra.thread_driver_types import TerminalResult, TerminalSettlement


def shutdown_cancelled(outcome: str, error: object = None) -> bool:
    """Whether this outcome is a shutdown's cancel, not the Turn's own ending."""
    return outcome == "cancelled" and shutting_down() and not isinstance(error, PlanLimitStop)


def shutdown_before_write(error: BaseException, evidence: ProviderWriteEvidence) -> bool:
    """Whether a shutdown cancelled a dispatch that shows no sign of a provider write."""
    return (
        isinstance(error, asyncio.CancelledError) and shutting_down()
        and not (evidence.accepted or evidence.ambiguous)
    )


def left_for_next_startup(
    turn_id: str, outcome: str, error: object = None,
) -> TerminalSettlement | None:
    """The result for a Turn to leave running, or None to end it as usual.

    Only a running Turn that owns an input never fenced for a write is left. Recovery
    claims that input again and never sends one that was written, or may have been.
    """
    if not shutdown_cancelled(outcome, error):
        return None
    connection = get_db()
    try:
        row = connection.execute(
            "SELECT t.thread_id FROM active_turns AS t WHERE t.id=? AND t.status='running' "
            "AND EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND delivery_state='queued' AND write_started_at IS NULL) "
            "AND NOT EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND write_started_at IS NOT NULL AND write_outcome IS NULL)",
            (turn_id,),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else TerminalSettlement(TerminalResult.LEFT_RUNNING, str(row[0]))
