"""A Claude Code Turn that closes blank after its window was refused is a usage cap.

``cc_runtime_events._on_rate_limit`` holds a refusing ``rate_limit_event``'s
reset time on the live handle; ``cc_accept._bind_turn`` clears it for each
Turn, so only the Turn it arrived in reads it. When that Turn closes with a
blank result, :func:`classify` decides it once: the result row
gets the usage-limit cause and the reset time, and the plan error is derived
from that same row, so the shared terminal seam arms the existing
provider-reset wait (as a visible cap and the Codex terminal already do)
instead of a blind re-run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from subagents.cc_event_context import CCEventContext

# The result row's cause for such a Turn; ``llm.error_cause`` maps it to usage_limit.
SWALLOWED_CAP_CAUSE = "usageLimitExceeded"
# The plan-facing error of such a Turn; the terminal seam classifies it as a
# provider limit.
SWALLOWED_CAP_ERROR = "usage_limit (Claude Code rate_limit_event refused the turn)"


def classify(
    ctx: CCEventContext, ev: dict, metadata: dict, is_error: bool, apply_now: bool,
) -> tuple[bool, str | None]:
    """Mark a blank close after a refusal as the cap; return the Turn's is_error and held reset.

    The held reset is None for any other close. Either shape counts (Claude Code's own ``is_error: true`` close, or the
    same close read as completed). Never for an answered, interrupted,
    apply-now or stopped Turn, nor one another classifier already named.
    """
    # Read tolerantly: result-row callers and their tests pass partial live stand-ins.
    reset_at = getattr(ctx.live, "provider_refused_reset_at", None)
    if (
        reset_at is None
        or apply_now
        or metadata.get("cause") is not None
        or metadata.get("stop_reason") == "interrupted"
        or getattr(getattr(ctx.live, "checkpoint_wait_scope", None), "stop_requested", False)
        or str(ev.get("result") or "").strip()
    ):
        return is_error, None
    metadata.update({"is_error": True, "cause": SWALLOWED_CAP_CAUSE})
    return True, reset_at


def plan_error(content: str, metadata: dict) -> str:
    """The plan error of a failed Turn: the cap for a row classified as a swallowed cap."""
    return SWALLOWED_CAP_ERROR if metadata.get("cause") == SWALLOWED_CAP_CAUSE else content
