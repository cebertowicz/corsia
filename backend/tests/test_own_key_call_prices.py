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


def test_the_providers_worked_case_prices_written_tokens_at_their_rate():
    """A Responses reply's written tokens are carved out and priced themselves.

    This fails before the reply's ``cache_write_tokens`` is read: the parser
    drops the field, the written tokens stay inside the prompt, and the call
    prices at $0.021 instead of $0.0249.
    """
    from types import SimpleNamespace

    from llm.providers.openai_translation import _parse_responses_response

    response = _parse_responses_response(SimpleNamespace(
        output_text="done", output=[], status="completed", usage=SimpleNamespace(
            input_tokens=12_000, output_tokens=500, total_tokens=12_500,
            input_tokens_details=SimpleNamespace(
                cached_tokens=4_000, cache_write_tokens=7_000,
            ),
        ),
    ), "openai/gpt-6.2-sol")
    usage = response.usage
    # The written tokens leave the input: 1,000 plain, 4,000 cached, 7,000
    # written, each priced once at its own rate.
    assert usage["prompt_tokens"] == 1_000
    assert usage["cache_read_tokens"] == 4_000
    assert usage["cache_creation_tokens"] == 7_000
    # gpt-6.2-sol: $2 in, $10 out, $2.50 write, $0.10 read per million.
    # 1,000 x $2 + 4,000 x $0.10 + 7,000 x $2.50 + 500 x $10, per million,
    # = $0.0249.
    assert usage["cost_usd"] == pytest.approx(0.0249)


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


def test_anthropic_price_with_all_four_counts_and_a_one_hour_part():
    from llm.pricing import calculate_cost

    usage = {"prompt_tokens": 1000, "completion_tokens": 500,
             "cache_creation_tokens": 2000, "cache_read_tokens": 3000,
             "cache_creation_5m_tokens": 1500, "cache_creation_1h_tokens": 500}
    # claude-sonnet-5-6: $2 in, $10 out, $2.50 5-minute write, $4 1-hour
    # write, $0.10 read per million.
    # 1000 x $2 + 500 x $10 + 1500 x $2.50 + 500 x $4 + 3000 x $0.10,
    # per million, = $0.01305.
    assert calculate_cost("anthropic/claude-sonnet-5-6", usage) == pytest.approx(0.01305)


def test_openai_price_above_the_long_context_bound():
    from llm.pricing import calculate_cost

    # gpt-6.2-sol bills its long vector above 272,000 input tokens: $4 in
    # and $15 out per million.
    above = {"prompt_tokens": 300_000, "completion_tokens": 5_000,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    # 300,000 x $4 + 5,000 x $15, per million = $1.275.
    assert calculate_cost("openai/gpt-6.2-sol", above) == pytest.approx(1.275)
    # At the bound itself the call is not above it, so it prices standard:
    # 272,000 x $2 + 5,000 x $10, per million = $0.594.
    at_bound = {"prompt_tokens": 272_000, "completion_tokens": 5_000,
                "cache_creation_tokens": 0, "cache_read_tokens": 0}
    assert calculate_cost("openai/gpt-6.2-sol", at_bound) == pytest.approx(0.594)


def test_a_one_hour_write_with_no_one_hour_rate_is_unknown(monkeypatch):
    import litellm

    from llm.pricing import calculate_cost

    monkeypatch.setattr(litellm, "model_cost", {
        "no-one-hour-rate": _map_entry(
            "anthropic",
            input_cost_per_token=2e-06,
            output_cost_per_token=1e-05,
            cache_creation_input_token_cost=2.5e-06,
        ),
    })
    usage = {"prompt_tokens": 0, "completion_tokens": 0,
             "cache_creation_tokens": 100, "cache_read_tokens": 0,
             "cache_creation_5m_tokens": 0, "cache_creation_1h_tokens": 100}
    assert calculate_cost("anthropic/no-one-hour-rate", usage) is None


def test_a_model_in_both_sources_takes_every_rate_from_the_list(monkeypatch):
    import litellm

    from llm.pricing import calculate_cost

    # The map carries the same id at other rates; the list's rates win whole.
    monkeypatch.setattr(litellm, "model_cost", {
        "claude-sonnet-5-6": _map_entry(
            "anthropic",
            input_cost_per_token=99e-06,
            output_cost_per_token=99e-06,
            cache_creation_input_token_cost=99e-06,
            cache_read_input_token_cost=99e-06,
        ),
    })
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 0,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    # The list's $2 input rate, not the map's $99.
    assert calculate_cost("anthropic/claude-sonnet-5-6", usage) == pytest.approx(2.0)


def test_a_rate_missing_from_the_list_stays_unknown_despite_the_map(monkeypatch):
    import litellm

    from llm import own_key_prices
    from llm.list_prices import ListPrice
    from llm.pricing import calculate_cost

    # Every listed own-key model now carries a cache-write rate, so the test
    # builds the listed price itself: "gpt-test" lists input, read and output
    # at $2.50, $0.25 and $15 per million, and no write rate. The list still
    # wins whole: the map's write rate never fills the list's missing one.
    monkeypatch.setattr(own_key_prices, "_LISTED", {"gpt-test": ListPrice(
        "gpt-test", 2.5, None, 0.25, 15, "test", "2026-12-26",
    )})
    monkeypatch.setattr(litellm, "model_cost", {
        "gpt-test": _map_entry(
            "openai",
            input_cost_per_token=99e-06,
            output_cost_per_token=99e-06,
            cache_creation_input_token_cost=99e-06,
        ),
    })
    usage = {"prompt_tokens": 10, "completion_tokens": 0,
             "cache_creation_tokens": 100, "cache_read_tokens": 0}
    assert calculate_cost("openai/gpt-test", usage) is None
    # Its uncached prompt still prices at the list's own $2.50 per million.
    plain = {"prompt_tokens": 100_000, "completion_tokens": 0,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    assert calculate_cost("openai/gpt-test", plain) == pytest.approx(0.25)


def _responses_reply(cached, written):
    """A raw Responses usage block: 12,000 input, 500 output."""
    from types import SimpleNamespace

    details = {"cached_tokens": cached}
    if written is not None:
        details["cache_write_tokens"] = written
    return SimpleNamespace(
        output_text="done", output=[], status="completed", usage=SimpleNamespace(
            input_tokens=12_000, output_tokens=500, total_tokens=12_500,
            input_tokens_details=SimpleNamespace(**details),
        ),
    )


def test_a_reply_without_the_write_count_keeps_its_counts_and_guards_the_price():
    from llm.providers.openai_translation import _parse_responses_response

    # The stored counts stay as they always were: the written share is not
    # reported, so nothing is carved out of the prompt.
    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=None), "openai/gpt-6.2-sol")
    usage = response.usage
    assert usage["prompt_tokens"] == 8_000
    assert usage["cache_read_tokens"] == 4_000
    assert usage["cache_creation_tokens"] == 0
    # The reply's own absence of the field is what carries to the price:
    # gpt-6.2-sol's write rate differs from its input rate, so the call is
    # unknown rather than priced on a guess.
    assert usage["cache_write_unreported"] is True
    assert usage["cost_usd"] is None

    # gpt-5.4 charges its input rate for writes, so the same reply prices
    # the same either way: 8,000 x $2.50 + 500 x $15, per million = $0.0275.
    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=None), "openai/gpt-5.4")
    usage = response.usage
    assert usage["cache_write_unreported"] is True
    assert usage["cost_usd"] == pytest.approx(0.0275)


def test_an_openai_reply_reporting_writes_never_carries_the_flag():
    from llm.providers.openai_translation import _parse_responses_response

    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=7_000), "openai/gpt-5.4")
    assert "cache_write_unreported" not in response.usage


def test_a_map_model_with_reported_writes_and_no_write_rate_gets_no_price(monkeypatch):
    import litellm

    from llm.providers.openai_translation import _parse_responses_response

    monkeypatch.setattr(litellm, "model_cost", {
        "no-write-rate": _map_entry(
            "openai", input_cost_per_token=2e-06, output_cost_per_token=1e-05,
        ),
    })
    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=7_000), "openai/no-write-rate")
    # The map cannot tell "no write charge" from "not listed": a positive
    # write bucket without a rate is unknown.
    assert response.usage["cache_creation_tokens"] == 7_000
    assert response.usage["cost_usd"] is None


def test_an_unreported_write_count_on_a_model_with_no_write_rate_is_unknown(monkeypatch):
    import litellm

    from llm.providers.openai_translation import _parse_responses_response

    monkeypatch.setattr(litellm, "model_cost", {
        "no-write-rate": _map_entry(
            "openai", input_cost_per_token=2e-06, output_cost_per_token=1e-05,
        ),
    })
    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=None), "openai/no-write-rate")
    assert response.usage["cost_usd"] is None


def test_the_long_context_bound_counts_the_whole_input():
    from types import SimpleNamespace

    from llm.providers.openai_translation import _parse_responses_response

    # 280,000 input of which 20,000 cached and 60,000 written: the prompt
    # alone (200,000) is below the 272,000 bound, but the whole input is
    # above it, so the call bills gpt-6.2-sol's long vector.
    reply = SimpleNamespace(
        output_text="done", output=[], status="completed", usage=SimpleNamespace(
            input_tokens=280_000, output_tokens=0, total_tokens=280_000,
            input_tokens_details=SimpleNamespace(
                cached_tokens=20_000, cache_write_tokens=60_000,
            ),
        ),
    )
    response = _parse_responses_response(reply, "openai/gpt-6.2-sol")
    usage = response.usage
    assert usage["prompt_tokens"] == 200_000
    assert "cache_write_unreported" not in usage
    # 200,000 x $4 + 60,000 x $5 + 20,000 x $0.20, per million = $1.104.
    assert usage["cost_usd"] == pytest.approx(1.104)


def test_a_model_in_neither_source_gets_no_price(monkeypatch):
    import litellm

    from llm.pricing import calculate_cost

    monkeypatch.setattr(litellm, "model_cost", {})
    usage = {"prompt_tokens": 100, "completion_tokens": 50,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    assert calculate_cost("openai/not-listed-anywhere", usage) is None
    assert calculate_cost("anthropic/not-listed-anywhere", usage) is None


def test_local_and_external_calls_get_no_own_key_price():
    from llm.pricing import calculate_cost

    usage = {"prompt_tokens": 100, "completion_tokens": 50,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    # The served names are on the maintained list, but a local call is
    # intentionally free and an External endpoint's charge is unknown.
    assert calculate_cost("omlx@local/claude-sonnet-5-6", usage) == 0.0
    assert calculate_cost("external@host/claude-sonnet-5-6", usage) is None


def test_a_long_call_of_a_map_model_with_a_missing_long_rate_is_unknown(monkeypatch):
    import litellm

    from llm.pricing import calculate_cost

    # Only the output long rate exists, so the bound comes from its name and
    # the long input rate is unknown: above the bound the call is unknown,
    # not priced at the standard rate; below it, the call prices standard.
    monkeypatch.setattr(litellm, "model_cost", {
        "half-long": _map_entry(
            "anthropic",
            input_cost_per_token=3e-06,
            output_cost_per_token=1.5e-05,
            output_cost_per_token_above_200k_tokens=3e-05,
        ),
    })
    above = {"prompt_tokens": 250_000, "completion_tokens": 0,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    assert calculate_cost("anthropic/half-long", above) is None
    below = {"prompt_tokens": 100_000, "completion_tokens": 0,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    # 100,000 x $3, per million = $0.3.
    assert calculate_cost("anthropic/half-long", below) == pytest.approx(0.3)
