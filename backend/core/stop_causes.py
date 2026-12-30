"""System causes a Stop can carry into a Turn's terminal (#2477 amendment 12)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

PLAN_LIMIT_REASON = "plan_limit_overage_off"
#: A harness Turn the vendor refused for a usage limit (the account is recorded limited).
VENDOR_LIMIT_REFUSAL_REASON = "vendor_usage_limit_refusal"
#: A harness Turn that failed on an account whose login has since been found signed out.
LOGIN_ENDED_REASON = "account_login_ended"
#: A harness Turn the provider refused because its context outgrew the window.
CONTEXT_OVERFLOW_REASON = "context_overflow.continue"
CLAUDE_LOGIN_RACE_REASON = "claude_login_race"
#: A harness Turn CORSIA's own loopback or write path ended, not the provider or a tool.
CORSIA_FAULT_REASON = "corsia_fault"
#: A Turn a person, or a system caller acting as one, stopped: no plan reminder may restart its agent.
USER_STOP_REASON = "stopped"


class PlanLimitStop(Exception):
    """A system Stop at the plan limit: its inputs return to the queue, not cancelled."""

    cause = PLAN_LIMIT_REASON

    def __init__(self) -> None:
        super().__init__(PLAN_LIMIT_REASON)


# The running Turns a Stop has been asked to end, and its cause; each matters only until its Turn ends.
_STOPS: dict[str, PlanLimitStop | None] = {}
# The starts now looking whether a Stop came for their Turn.
_LOOKING: dict[str, threading.Event] = {}


def mark_stop(turn_id: str, cause: PlanLimitStop | None = None) -> None:
    """Record, before any runtime is asked, that a Stop is ending this Turn; a user's Stop (no cause) wins."""
    if cause is None or turn_id not in _STOPS:
        _STOPS[turn_id] = cause
    if (stopped := _LOOKING.get(turn_id)) is not None:
        stopped.set()


def clear_stop(turn_id: str) -> None:
    """Forget the Stop of a Turn that has ended."""
    _STOPS.pop(turn_id, None)


def being_stopped(turn_id: str) -> bool:
    """Whether a Stop is ending this Turn now."""
    return turn_id in _STOPS


@contextmanager
def looking_for_stop(turn_id: str) -> Iterator[Callable[[], bool]]:
    """Whether a Stop was ending this Turn at any moment of the block, even one already saved and forgotten."""
    stopped = _LOOKING[turn_id] = threading.Event()
    if being_stopped(turn_id):
        stopped.set()
    try:
        yield stopped.is_set
    finally:
        _LOOKING.pop(turn_id, None)


def plan_limit_stop(turn_id: str) -> PlanLimitStop | None:
    """The plan-limit Stop now ending this Turn, whose unwritten input goes back to the queue."""
    return _STOPS.get(turn_id)


class ContextOverflowEnd(Exception):
    """A harness Turn the provider refused for size: it ends ``error`` and runs once more.

    The harness has already dropped the provider session, so the successor is
    prepared cold from CORSIA's history and its boundary folds what no longer fits.
    """

    cause = CONTEXT_OVERFLOW_REASON


class ClaudeLoginRaceEnd(Exception):
    """A Claude login answered after the CLI reported its sign-in expired."""

    cause = CLAUDE_LOGIN_RACE_REASON


class CorsiaFaultEnd(Exception):
    """A harness Turn ended by a fault of CORSIA's own: it ends ``error`` and runs once more."""

    cause = CORSIA_FAULT_REASON


def terminal_cause(turn_id: str, outcome: str, error):
    """Whether a user's Stop ended this Turn, the error left to act on, and the reason to store.

    A Stop's own cause wins whichever path commits the cancel, and a user's Stop wins over a
    plan limit: the stopped Turn must not queue its input again.
    """
    if outcome == "cancelled" and turn_id in _STOPS:
        error = _STOPS[turn_id]
        if error is None:
            return True, None, USER_STOP_REASON
    return False, error, str(error) if error is not None else None


def is_corsia_fault(error: object, saved: tuple[object, ...] = ()) -> bool:
    """Whether a harness Turn ended because CORSIA itself could not keep up (#1853).

    Two faults, both ours and transient: the tool bridge gave up waiting for the
    Assistant Step its call belongs to, or write admission refused a write. A
    refused event-pump write crashes the reader with the refusal's tag; a refused
    save of a finished tool's result carries the refusal as its cause (#3658).
    ``saved`` is what the exit then managed to save: unless that is every finished
    result, a re-run could repeat a call it cannot see, so the Turn ends visibly.
    """
    from core._tool_result_delivery_support import ToolStepBindingTimeout
    from infra.write_admission import ADMISSION_TIMEOUT, sqlite_errorname_tag
    from tools.recorded_call import CompletedToolFailure

    if isinstance(error, ToolStepBindingTimeout):
        return True
    if isinstance(error, CompletedToolFailure):
        refused = error.__cause__ is not None and ADMISSION_TIMEOUT in sqlite_errorname_tag(error.__cause__)
        return refused and len(saved) == len(error.completed)
    return isinstance(error, str) and f"[{ADMISSION_TIMEOUT}]" in error


def frame_cause(error: object) -> dict[str, str]:
    """The ``turn_cancelled`` frame field for a system cause; empty for a user Stop."""
    return {"cause": error.cause} if isinstance(error, PlanLimitStop) else {}
