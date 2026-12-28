"""What a process shutdown does with the Turns it interrupts, and with queued input.

A shutdown cancels the tasks that drive Turns, and an interrupted Turn ends ``cancelled``.
Two kinds are left running instead, as a crash at the same moment leaves them, for
``recover_threads`` to end at the next startup: a Turn holding input that never reached a
provider, which is claimed again (#4406), and a Turn whose open tool call the stop signal
itself ended, whose agent is woken to continue (#4622). A Turn still preparing when the stop
begins may finish preparing uncancelled: ``thread_execution`` checks before its write fence and
leaves it running too, unsent (#4676). Input that arrives once the stop has begun waits in the
queue for that startup. A frame a session this process is closing refuses before its write is
that same cancellation, so its Turn is left running too (#5359). A person's Stop commits its own
terminal (``ws.stop_control``) and still ends them all.
"""

from __future__ import annotations

import asyncio

from core.stop_causes import PlanLimitStop
from infra.app_loop import shutting_down
from infra.database import get_db, write_transaction
from infra.provider_write_evidence import ProviderWriteEvidence
from infra.thread_driver_types import TerminalResult, TerminalSettlement

# The Turns whose open tool call the stop signal ended; they matter only until this process exits.
_CUT_OFF: set[str] = set()


def cut_off(turn_id: str) -> None:
    """Record that the stop signal is ending this Turn's open tool call."""
    _CUT_OFF.add(turn_id)


def shutdown_cancelled(outcome: str, error: object = None) -> bool:
    """Whether this outcome is a shutdown's cancel, not the Turn's own ending."""
    return outcome == "cancelled" and shutting_down() and not isinstance(error, PlanLimitStop)


def shutdown_before_write(error: BaseException, evidence: ProviderWriteEvidence) -> bool:
    """Whether a shutdown cancelled a dispatch that shows no sign of a provider write."""
    return (
        isinstance(error, asyncio.CancelledError) and shutting_down()
        and not (evidence.accepted or evidence.ambiguous)
    )


def stopped_before_write(error: BaseException, evidence: ProviderWriteEvidence) -> bool:
    """Whether the Turn's own Stop ended an unwritten dispatch that runs in its sender's task.

    Such a Stop also arrives as ``CancelledError``; only ``Task.cancelling()`` tells it from a
    cancel of the sender, which stays a cancellation.
    """
    if not isinstance(error, asyncio.CancelledError) or shutting_down():
        return False
    task = asyncio.current_task()
    return not (evidence.accepted or evidence.ambiguous) and task is not None and not task.cancelling()


def closing_refusal(message: str) -> BaseException:
    """The exception for a provider write a session refuses because it is closing.

    While this process is shutting down that is a cancellation, as a Stop at the same point
    is, so the input keeps its claim and the next startup takes it again. At any other time it
    is the error it always was: a session closing outside a shutdown ended on its own terms.
    """
    return asyncio.CancelledError(message) if shutting_down() else RuntimeError(message)


def holds_new_turns(*, db=None) -> bool:
    """Whether queued input waits for the next startup: this process is stopping, or a restart holds it."""
    from automation.self_restart import restart_holds_new_work

    return shutting_down() or restart_holds_new_work(db=db)


def claim_idle_turn(thread_id: str, *, held=None, db=None, **claim):
    """``start_idle_turn`` for work that must wait for a restart; ``held`` is the answer while it does.

    The hold is read inside the claim's own write, so a restart cannot begin between the two.
    Startup recovery calls ``start_idle_turn`` itself: it claims while the restart still holds new work.
    """
    from infra.thread_inputs import start_idle_turn

    with write_transaction(db, scope="start_idle_turn") as connection:
        if holds_new_turns(db=connection):
            return held
        return start_idle_turn(thread_id, db=connection, **claim)


def left_for_next_startup(
    turn_id: str, outcome: str, error: object = None,
) -> TerminalSettlement | None:
    """The result for a Turn to leave running, or None to end it as usual.

    Recovery claims again an input never fenced for a write, and never sends one that was
    written, or may have been. It also wakes the agent, so a cut-off Turn with an ambiguous
    input ends here instead: nothing may answer that input automatically.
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
            "OR (? AND NOT EXISTS (SELECT 1 FROM messages WHERE active_turn_id=t.id "
            "AND write_outcome='ambiguous')))",
            (turn_id, turn_id in _CUT_OFF),
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else TerminalSettlement(TerminalResult.LEFT_RUNNING, str(row[0]))
