"""Value objects shared by every provider fork kind."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeAlias

from history.types import PortableHistoryProjection
from llm.resolution import ExecutionTarget

# Output and tool round-trip room reserved by every disposable fork.
FORK_OUTPUT_TOKENS = 16_384
FORK_TOOL_ROUND_TRIP_TOKENS = 4_096
# Persisted diagnostic value; retained checkpoint rows must still render warnings.
FORK_CONTEXT_TRUNCATED = "checkpoint_context_truncated"
#: Persisted prefix of a diagnostic whose body is assistant output cut short by
#: a provider error other than truncation; the provider's own detail follows it.
FORK_PARTIAL_PROVIDER_ERROR = "checkpoint_partial_provider_error"


def partial_provider_error(detail: str) -> str:
    """Mark a fork diagnostic as a partial body under a provider error (idempotent)."""
    if detail.startswith(FORK_PARTIAL_PROVIDER_ERROR):
        return detail
    return f"{FORK_PARTIAL_PROVIDER_ERROR}: {detail}"


def is_partial_provider_error(diagnostic: str | None) -> bool:
    return bool(diagnostic) and str(diagnostic).startswith(FORK_PARTIAL_PROVIDER_ERROR)


ColdInputCallback: TypeAlias = Callable[[int | None], Awaitable[None]]

# (call key, model the vendor reported for the call or None, measured usage)
ForkUsageCallback: TypeAlias = Callable[[str, str | None, dict[str, Any]], Awaitable[None]]


class ForkNotAdmitted(RuntimeError):
    """The caller could not admit one provider invocation right now."""


class NothingNewerToFold(ForkNotAdmitted):
    """No history boundary follows the installed floor, so no fold can start."""


@dataclass(frozen=True, slots=True)
class ColdForkSource:
    """Frozen history and mandatory continuity, before the writer's one fit."""

    projection: PortableHistoryProjection
    protected_blocks: tuple[dict[str, str], ...]


@dataclass(frozen=True, slots=True)
class ProviderForkRequest:
    """Frozen input for one provider fork."""

    fork_id: str
    thread_id: str
    target: ExecutionTarget
    instruction: str
    reasoning_effort: str | None
    working_dir: str
    #: Ordered warm-admission alternatives; adapters fall back to ``instruction``.
    instruction_candidates: tuple[str, ...] = ()
    cold_source: ColdForkSource | None = None
    binary: str | None = None
    warm_source: object | None = None
    mcp_config: str | None = None
    max_output_tokens: int = FORK_OUTPUT_TOKENS
    #: The parent's measured fixed prompt plus tool definitions (0 = unmeasured);
    #: sizes a Native fork's output.
    carried_tokens: int = 0
    tool_registry: object | None = None
    dynamic_tool_specs: tuple[dict[str, Any], ...] = ()
    developer_instructions: str | None = None
    on_usage: ForkUsageCallback | None = None
    vendor_account_id: str | None = None
    vendor_account_bound: bool = False
    vendor_account_receipt: object | None = None
    vendor_launch: object | None = None


@dataclass(frozen=True, slots=True)
class ProviderForkResult:
    """Exact model body and provider usage captured from one invocation."""

    raw_body: str
    usage: dict[str, Any] | None
    diagnostic: str | None = None


class ProviderForkRejected(RuntimeError):
    """The provider invocation ended without producing fork content."""


# The frozen warm prefix no longer matches at launch; raised before the fork starts, so nothing was written.
WARM_PREFIX_CHANGED = "warm_prefix_changed"


class WarmForkUnusable(ProviderForkRejected):
    """The warm fork cannot hold its own input before generation."""

    def __init__(self, *args: object, reason: str = "warm_fork_over_window") -> None:
        super().__init__(*args)
        self.reason = reason


class ForkInputExhausted(ProviderForkRejected):
    """The fork's grown input ran out of room before it wrote any narrative.

    Either CORSIA's own bound stopped the next call or the provider refused it
    for size; a reply that ran out of output is not this.
    """

    reason = "fork_input_exhausted"
