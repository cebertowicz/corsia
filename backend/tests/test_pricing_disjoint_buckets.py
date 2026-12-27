"""Cost is priced from disjoint token buckets, with nothing deducted twice."""

from __future__ import annotations

from unittest.mock import patch

import pytest


def _cost_for(usage: dict) -> float | None:
    """Price ``usage`` for an own-key model with a distinct rate per bucket."""
    import litellm

    from llm import pricing

    rates = {
        "litellm_provider": "anthropic",
        "input_cost_per_token": 1e-06,                    # $1 per million
        "output_cost_per_token": 1e-05,                   # $10
        "cache_creation_input_token_cost": 2e-06,         # $2
        "cache_read_input_token_cost": 1e-07,             # $0.10
    }
    with patch.object(litellm, "model_cost", {"disjoint-test": rates}):
        return pricing.calculate_cost("anthropic/disjoint-test", usage)


def test_uncached_prompt_is_billed_even_when_cache_traffic_is_larger():
    """A cache-heavy turn still pays for its fresh prompt tokens.

    ``prompt_tokens`` is the uncached remainder, so deducting the cache buckets
    from it billed real tokens at zero whenever cache traffic exceeded the
    fresh prompt -- the normal case on a warm thread.
    """
    cost = _cost_for({
        "prompt_tokens": 100,
        "completion_tokens": 0,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 300,
    })
    # 100 fresh @$1 + 300 cache reads @$0.10, per million = $0.00013
    assert cost == pytest.approx(0.00013)


def test_each_bucket_is_priced_on_its_own_rate():
    cost = _cost_for({
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cache_creation_tokens": 20,
        "cache_read_tokens": 40,
    })
    # 10 x $1 + 5 x $10 + 20 x $2 + 40 x $0.10, per million = $0.000104
    assert cost == pytest.approx(0.000104)


def test_missing_buckets_remain_unknown_without_failing():
    assert _cost_for({}) is None