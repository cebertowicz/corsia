"""Claude's 5-minute / 1-hour prompt-cache write breakdown.

Both numbers or neither, never derived: ``cache_creation_tokens`` is the
combined figure the vendor publishes, and the breakdown is the vendor's own
detail of how that combined figure splits.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from infra.provider_usage import TokenUsage


def nonnegative_count(value: Any) -> int | None:
    """Return a nonnegative integral count, or None when unusable.

    Provider telemetry arrives as untrusted JSON: booleans, strings, NaN, and
    negatives all appear in practice and none of them are token counts.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        return None
    count = int(value)
    return count if count >= 0 else None


def cache_write_split_from(usage: Any) -> tuple[int, int] | None:
    """Read the vendor's 5-minute / 1-hour cache-write counts from a usage block.

    The Anthropic usage block may carry ``cache_creation`` as a plain mapping
    (raw stream frames) or as an SDK object (the API key adapters); both are
    accepted. The split exists only when both counts are present and usable:
    a reported 0 is a measurement, an absent or unusable count is not, and one
    number is never derived from the other or from the write total.
    """
    block = usage.get("cache_creation") if isinstance(usage, Mapping) else getattr(usage, "cache_creation", None)
    if block is None:
        return None
    if isinstance(block, Mapping):
        five, one_hour = block.get("ephemeral_5m_input_tokens"), block.get("ephemeral_1h_input_tokens")
    else:
        five = getattr(block, "ephemeral_5m_input_tokens", None)
        one_hour = getattr(block, "ephemeral_1h_input_tokens", None)
    split_5m, split_1h = nonnegative_count(five), nonnegative_count(one_hour)
    if split_5m is None or split_1h is None:
        return None
    return (split_5m, split_1h)


def add_split(a: TokenUsage, b: TokenUsage) -> tuple[int, int] | None:
    """The split of ``a + b``: the per-number sum when every writing part knows it.

    A part whose write count is a measured 0 contributes nothing, so a
    zeroed starting value does not erase a split. A part with a measured
    write and no split, or with an unreported write count, makes the sum's
    split unknown.
    """
    total: tuple[int, int] | None = None
    for usage in (a, b):
        if "cache_write" in usage.unreported:
            return None
        if usage.cache_write == 0:
            continue
        if usage.cache_write_split is None:
            return None
        total = (
            total[0] + usage.cache_write_split[0],
            total[1] + usage.cache_write_split[1],
        ) if total is not None else usage.cache_write_split
    return total
