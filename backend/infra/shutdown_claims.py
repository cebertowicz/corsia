"""What a process shutdown does with the Turns it interrupts, and with queued input.

A shutdown cancels the tasks that drive Turns. Ending such a Turn ``cancelled`` would
end its input with it, or leave its work stopped with nothing to resume it (#4406, #4622).
So the Turn is left running, as a crash at the same moment leaves it: ``recover_threads``
ends it at the next startup, claims an input that was never written again, and wakes the
agent to continue. Input that arrives once the stop has begun waits in the queue for that
startup. A person's Stop commits its own terminal (``ws.stop_control``) and still ends both.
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


def holds_new_turns(*, db=None) -> bool:
    """Whether queued input waits for the next startup: this process is stopping, or a restart holds it."""
    from automation.self_restart import restart_holds_new_work

    return shutting_down() or restart_holds_new_work(db=db)


def left_for_next_startup(
    turn_id: str, outcome: str, error: object = None,
) -> TerminalSettlement | None:
    """The result for a Turn to leave running, or None to end it as usual.

    Recovery ends the Turn, claims again an input never fenced for a write, and wakes the
    agent to continue. It never sends an input that was written, or may have been. So a
    Turn whose write is unsettled ends here, as does one whose only input may or may not
    have arrived: nothing may answer that input automatically.
    """
    if not shutdown_cancelled(outcome, error):
        return None
    connection = get_db()
    try:
        row = connection.execute(
            "SELECT t.thread_id FROM active_turns AS t WHERE t.id=? AND t.status='running' "
            "AND NOT EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND write_started_at IS NOT NULL AND write_outcome IS NULL) "
            "AND (EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND delivery_state='queued' AND write_started_at IS NULL) "
            "OR NOT EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND write_outcome='ambiguous'))",
            (turn_id,),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else TerminalSettlement(TerminalResult.LEFT_RUNNING, str(row[0]))
