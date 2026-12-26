"""Calls on a person's own Anthropic or OpenAI key price at published rates.

An own-key call is the one kind of call with a real charge; it used to be
stored with no cost because the ``model_pricing`` table nothing writes to had
no rows. These tests prove the call-time price instead: hand-worked sums
against the maintained list, and rates read from a test-set LiteLLM map.
No test reads the network.
"""

from __future__ import annotations

import pytest


def test_own_key_anthropic_call_gets_a_cost():
    """An own-key Anthropic call with ordinary usage gets its cost.

    This fails on dev: ``calculate_cost`` reads the ``model_pricing`` table,
    nothing writes to it, so the call comes back without a cost.
    """
    from llm.pricing import calculate_cost

    usage = {"prompt_tokens": 1000, "completion_tokens": 500,
             "cache_creation_tokens": 2000, "cache_read_tokens": 3000}
    # claude-sonnet-5-6 on the maintained list: $2 in, $10 out, $2.50 write
    # and $0.10 read per million tokens.
    # 1000 x $2 + 500 x $10 + 2000 x $2.50 + 3000 x $0.10, per million,
    # = $0.0123.
    assert calculate_cost("anthropic/claude-sonnet-5-6", usage) == pytest.approx(0.0123)


def _map_entry(provider: str, **rates: float) -> dict:
    """One LiteLLM map entry: its provider plus dollar-per-token rates."""
    return {"litellm_provider": provider, **rates}


def test_only_own_key_selectors_answer():
    from llm.own_key_prices import own_key_price

    assert own_key_price("claude-sonnet-5-6") is None  # no provider on the wire
    assert own_key_price("claude-code/claude-sonnet-5-6") is None
    assert own_key_price("omlx@local/claude-sonnet-5-6") is None
    assert own_key_price("external@host/gpt-5.4") is None
    assert own_key_price("anthropic/") is None


def test_the_maintained_list_wins_for_its_exact_id():
    from llm.list_prices import LIST_PRICES
    from llm.own_key_prices import own_key_price

    listed = next(p for p in LIST_PRICES if p.model == "gpt-5.4" and p.listing is None)
    assert own_key_price("openai/gpt-5.4") is listed


def test_a_model_only_in_the_map_is_priced(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "map-only": _map_entry(
            "anthropic",
            input_cost_per_token=3e-06,
            output_cost_per_token=1.5e-05,
            cache_creation_input_token_cost=3.75e-06,
            cache_read_input_token_cost=3e-07,
            cache_creation_input_token_cost_above_1hr=6e-06,
        ),
        # The provider-prefixed entry is read when the bare id is absent.
        "anthropic/prefixed-only": _map_entry(
            "anthropic", input_cost_per_token=3e-06, output_cost_per_token=1.5e-05,
        ),
    })
    price = own_key_price("anthropic/map-only")
    assert price is not None
    assert (price.input_per_million, price.output_per_million) == pytest.approx((3.0, 15.0))
    assert price.cache_write_per_million == pytest.approx(3.75)
    assert price.cache_read_per_million == pytest.approx(0.30)
    assert price.one_hour_cache_write_per_million == pytest.approx(6.0)
    assert price.long_context_above_input_tokens is None
    assert own_key_price("anthropic/prefixed-only") is not None


def test_rates_that_are_not_positive_finite_numbers_are_unknown(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "no-output": {"litellm_provider": "anthropic", "input_cost_per_token": 3e-06},
        "zero-input": {"litellm_provider": "anthropic", "input_cost_per_token": 0,
                       "output_cost_per_token": 1.5e-05},
        "nan-output": {"litellm_provider": "anthropic", "input_cost_per_token": 3e-06,
                       "output_cost_per_token": float("nan")},
    })
    assert own_key_price("anthropic/no-output") is None
    assert own_key_price("anthropic/zero-input") is None
    assert own_key_price("anthropic/nan-output") is None


def test_a_wrong_provider_gets_no_price(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "bare-wrong-provider": _map_entry(
            "azure", input_cost_per_token=3e-06, output_cost_per_token=1.5e-05,
        ),
        "openai/prefixed-wrong-provider": _map_entry(
            "azure", input_cost_per_token=3e-06, output_cost_per_token=1.5e-05,
        ),
    })
    assert own_key_price("openai/bare-wrong-provider") is None
    assert own_key_price("openai/prefixed-wrong-provider") is None


def test_a_similar_name_gets_no_price(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "gpt-x-20250101": _map_entry(
            "openai", input_cost_per_token=3e-06, output_cost_per_token=1.5e-05,
        ),
        "gpt-x-mini": _map_entry(
            "openai", input_cost_per_token=3e-06, output_cost_per_token=1.5e-05,
        ),
    })
    assert own_key_price("openai/gpt-x") is None


def test_two_long_context_bounds_get_no_price(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "two-bounds": _map_entry(
            "anthropic",
            input_cost_per_token=3e-06,
            output_cost_per_token=1.5e-05,
            input_cost_per_token_above_200k_tokens=6e-06,
            input_cost_per_token_above_272k_tokens=9e-06,
        ),
    })
    assert own_key_price("anthropic/two-bounds") is None


def test_a_map_model_takes_its_long_bound_from_the_field_names(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "bounded": _map_entry(
            "anthropic",
            input_cost_per_token=3e-06,
            output_cost_per_token=1.5e-05,
            input_cost_per_token_above_200k_tokens=6e-06,
            output_cost_per_token_above_200k_tokens=3e-05,
        ),
    })
    price = own_key_price("anthropic/bounded")
    assert price is not None
    assert price.long_context_above_input_tokens == 200_000
    assert price.long_input_per_million == pytest.approx(6.0)
    assert price.long_output_per_million == pytest.approx(30.0)


def test_a_missing_long_rate_stays_unknown(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    # Only the output long rate exists, so the bound comes from its name and
    # the long input rate stays unknown: a long call is unknown, not standard.
    monkeypatch.setattr(litellm, "model_cost", {
        "half-long": _map_entry(
            "anthropic",
            input_cost_per_token=3e-06,
            output_cost_per_token=1.5e-05,
            output_cost_per_token_above_200k_tokens=3e-05,
        ),
    })
    price = own_key_price("anthropic/half-long")
    assert price is not None
    assert price.long_context_above_input_tokens == 200_000
    assert price.long_input_per_million is None
    assert price.long_output_per_million == pytest.approx(30.0)


def test_a_replaced_map_changes_the_next_read(monkeypatch):
    import litellm

    from llm.own_key_prices import own_key_price

    monkeypatch.setattr(litellm, "model_cost", {
        "swapped": _map_entry("openai", input_cost_per_token=1e-06,
                              output_cost_per_token=1e-05),
    })
    first = own_key_price("openai/swapped")
    assert first is not None and first.input_per_million == pytest.approx(1.0)
    monkeypatch.setattr(litellm, "model_cost", {
        "swapped": _map_entry("openai", input_cost_per_token=4e-06,
                              output_cost_per_token=1e-05),
    })
    second = own_key_price("openai/swapped")
    assert second is not None and second.input_per_million == pytest.approx(4.0)
    # The first read's price is unchanged by the replacement.
    assert first.input_per_million == pytest.approx(1.0)