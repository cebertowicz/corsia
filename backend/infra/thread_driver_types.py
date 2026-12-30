"""Result datatypes projected by the canonical Turn/input transition owner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from infra.idle_checkpoints import IdleCheckpointDue
from infra.input_admission import AcceptedInput
from infra.thread_input_types import TurnAdmission

if TYPE_CHECKING:
    import sqlite3

    from automation.turn_end_effects import TurnEndEffects


class TerminalResult(str, Enum):
    """Outcome of the exact Turn terminal compare-and-set."""

    APPLIED = "applied"
    ALREADY_SAME_OUTCOME = "already_same_outcome"
    CONFLICTING_TERMINAL = "conflicting_terminal"
    # Nothing was committed: startup recovery ends this Turn (``infra.shutdown_claims``).
    LEFT_RUNNING = "left_running"

    @property
    def releases_owner(self) -> bool:
        """Whether the runtime that asked for this terminal is done with the Turn."""
        return self in (TerminalResult.APPLIED, TerminalResult.LEFT_RUNNING)


@dataclass(frozen=True, slots=True)
class TerminalSettlement:
    """Durable effects committed by one terminal winner."""

    result: TerminalResult
    thread_id: str | None
    successor: TurnAdmission | None = None
    wake_thread_ids: tuple[str, ...] = ()
    switch_transition: object | None = None
    switch_request: object | None = None
    plan_dispatches_unknown: int = 0
    idle_checkpoint: IdleCheckpointDue | None = None
    failed_message_ids: tuple[str, ...] = ()
    probe_outcome: str | None = None
    # Set only by a process-exit terminal, which has no result event to record
    # it; driven with the settlement by ``turn_core.drive_turn_settlement``.
    turn_end_effects: TurnEndEffects | None = None
    admission_failure_notice: tuple[tuple[str, ...], bool] = ((), False)


@dataclass(frozen=True, slots=True)
class StartupRecovery:
    """Actions made runnable by the one startup recovery transaction."""

    settlements: tuple[TerminalSettlement, ...]
    batches: tuple[TurnAdmission, ...]
    # (thread_id, turn_id) of each Turn recovery ended; those Turns never saw
    # the canonical turn-end hook, so the drive phase records it for them.
    ended_turns: tuple[tuple[str, str], ...] = ()
    recovered_wake_threads: tuple[str, ...] = ()
    registered_recovery_turns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InputAdmission:
    """One accepted input and the Turn it atomically started, if idle."""

    accepted: AcceptedInput
    batch: TurnAdmission | None
    held_for_restart: bool = False
    passive: AcceptedInput | None = None


class InputWrite(Protocol):
    """What a sender writes in the same transaction as its input.

    It is called inside the open write and calls ``admit`` once, with the text to send,
    which it leaves on ``text`` for whoever shows the input. If it raises, nothing is sent.
    """

    text: str

    def __call__(
        self, db: sqlite3.Connection, thread_id: str, admit: Callable[[str], InputAdmission],
    ) -> InputAdmission: ...
