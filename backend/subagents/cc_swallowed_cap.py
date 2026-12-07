"""A Claude Code Turn that closes blank after its window was refused is a usage cap.

``cc_runtime_events._on_rate_limit`` holds a refusing ``rate_limit_event``'s
reset time on the live handle for the Turn. When the Turn then closes with a
blank result, it errors with ``SWALLOWED_CAP_ERROR`` and that reset time, so
the shared terminal seam arms the existing provider-reset wait (as a visible
cap and the Codex terminal already do) instead of a blind re-run.
"""

from __future__ import annotations

# The plan-facing error of such a Turn; the terminal seam classifies it as a
# provider limit.
SWALLOWED_CAP_ERROR = "usage_limit (Claude Code rate_limit_event refused the turn)"


def errors_blank_close(ctx, ev: dict, metadata: dict, is_error: bool, apply_now: bool) -> bool:
    """Error a blank close read as completed after a refusal; return the Turn's is_error.

    Never for an answered, interrupted, apply-now or stopped Turn.
    """
    if (
        is_error
        or apply_now
        or metadata.get("stop_reason") == "interrupted"
        or getattr(getattr(ctx.live, "checkpoint_wait_scope", None), "stop_requested", False)
        or getattr(ctx.live, "provider_refused_reset_at", None) is None
        or str(ev.get("result") or "").strip()
    ):
        return is_error
    metadata.update({"is_error": True, "cause": "usageLimitExceeded"})
    return True


def plan_error(content: str, reset_at: str | None) -> str:
    """A blank failed close after a refusal is the cap; any other error keeps its text."""
    return SWALLOWED_CAP_ERROR if reset_at is not None and not content.strip() else content
