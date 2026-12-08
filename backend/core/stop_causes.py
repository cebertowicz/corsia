"""System causes a Stop can carry into a Turn's terminal (#2477 amendment 12)."""

from __future__ import annotations

PLAN_LIMIT_REASON = "plan_limit_overage_off"
#: A harness Turn the vendor refused for a usage limit (the account is recorded limited).
VENDOR_LIMIT_REFUSAL_REASON = "vendor_usage_limit_refusal"
#: A harness Turn the provider refused because its context outgrew the window.
CONTEXT_OVERFLOW_REASON = "context_overflow.continue"
CLAUDE_LOGIN_RACE_REASON = "claude_login_race"
#: A harness Turn CORSIA's own loopback or write path ended, not the provider or a tool.
CORSIA_FAULT_REASON = "corsia_fault"


class PlanLimitStop(Exception):
    """A system Stop at the plan limit: its inputs return to the queue, not cancelled."""

    cause = PLAN_LIMIT_REASON

    def __init__(self) -> None:
        super().__init__(PLAN_LIMIT_REASON)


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


def is_corsia_fault(error: object) -> bool:
    """Whether a harness Turn ended because CORSIA itself could not keep up (#1853).

    Two faults, both ours and transient: the tool bridge gave up waiting for the
    Assistant Step its call belongs to, or write admission refused one of the
    event pump's writes, which crashes the reader with that refusal's tag.
    """
    from core._tool_result_delivery_support import ToolStepBindingTimeout
    from infra.write_admission import ADMISSION_TIMEOUT

    if isinstance(error, ToolStepBindingTimeout):
        return True
    return isinstance(error, str) and f"[{ADMISSION_TIMEOUT}]" in error


def frame_cause(error: object) -> dict[str, str]:
    """The ``turn_cancelled`` frame field for a system cause; empty for a user Stop."""
    return {"cause": error.cause} if isinstance(error, PlanLimitStop) else {}
