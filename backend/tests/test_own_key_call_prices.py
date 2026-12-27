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
    # the same either way: 8,000 x $2.50 + 4,000 x $0.25 + 500 x $15, per
    # million = $0.0285.
    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=None), "openai/gpt-5.4")
    usage = response.usage
    assert usage["cache_write_unreported"] is True
    assert usage["cost_usd"] == pytest.approx(0.0285)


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


# A call made with an ``api_base`` went to a server the person configured,
# never to the vendor, whatever name it carries. Each case below serves a name
# that is on the list, once with no ``api_base`` and once with one.
_API_BASES = [None, "http://127.0.0.1:8000/v1"]


def _litellm_usage():
    """100 input and 50 output: $0.001 at gpt-5.4's $2.50 and $15 per million.

    The cached count is reported, as 0: without it the call is unmeasured and
    gets no price whatever its ``api_base``, which would prove nothing.
    """
    from types import SimpleNamespace

    return SimpleNamespace(
        prompt_tokens=100, completion_tokens=50, total_tokens=150,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
    )


def _litellm_reply():
    from types import SimpleNamespace

    message = SimpleNamespace(content="done", tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=_litellm_usage(),
    )


async def _litellm_stream():
    from types import SimpleNamespace

    delta = SimpleNamespace(content="done", reasoning_content=None, tool_calls=None)
    yield SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason="stop")],
        usage=_litellm_usage(),
    )


async def _litellm_acompletion(**kwargs):
    return _litellm_stream() if kwargs.get("stream") else _litellm_reply()


async def _ignore_chunk(_chunk):
    pass


@pytest.mark.parametrize("api_base", _API_BASES)
def test_parse_response_prices_only_a_call_with_no_api_base(api_base):
    from llm.base import parse_response

    response = parse_response(_litellm_reply(), model="openai/gpt-5.4", api_base=api_base)
    assert response.usage["cost_usd"] == (None if api_base else pytest.approx(0.001))


@pytest.mark.asyncio
@pytest.mark.parametrize("api_base", _API_BASES)
async def test_the_litellm_stream_prices_only_a_call_with_no_api_base(monkeypatch, api_base):
    from llm import base

    monkeypatch.setattr(base, "acompletion", _litellm_acompletion)
    kwargs = {"messages": []}
    if api_base:
        kwargs["api_base"] = api_base
    response = await base._streaming_completion(kwargs, "openai/gpt-5.4", None, _ignore_chunk)
    assert response.usage["cost_usd"] == (None if api_base else pytest.approx(0.001))


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("api_base", _API_BASES)
async def test_the_anthropic_client_prices_only_a_call_with_no_api_base(
    monkeypatch, api_base, streaming,
):
    """Both of ``_annotate_usage``'s callers, from the public entry down."""
    from types import SimpleNamespace

    from llm.providers import anthropic

    usage = SimpleNamespace(
        input_tokens=100, output_tokens=50, cache_creation_input_tokens=0,
        cache_read_input_tokens=0, cache_creation=None,
    )

    async def events():
        yield SimpleNamespace(
            type="message_start", message=SimpleNamespace(model="claude", usage=usage),
        )
        yield SimpleNamespace(type="message_stop")

    async def create(**kwargs):
        if kwargs.get("stream"):
            return events()
        return SimpleNamespace(content=[], stop_reason="end_turn", usage=usage)

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(anthropic, "_get_client", lambda *_args: client)
    response = await anthropic.anthropic_completion(
        [{"role": "user", "content": "hi"}], model="anthropic/claude-sonnet-5-6",
        max_tokens=100, api_base=api_base,
        on_content_chunk=_ignore_chunk if streaming else None,
    )
    # claude-sonnet-5-6: 100 x $2 + 50 x $10, per million = $0.0007.
    assert response.usage["cost_usd"] == (None if api_base else pytest.approx(0.0007))


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("api_base", _API_BASES)
async def test_the_responses_parsers_see_only_calls_with_no_api_base(
    monkeypatch, api_base, streaming,
):
    """The two Responses parsers take no ``api_base``: the router's job.

    ``chat_completion`` sends an ``openai/`` call to the Responses client only
    when it has no ``api_base``; one that has it goes through litellm.
    """
    from types import SimpleNamespace

    from llm import base, router
    from llm.providers import openai

    reply = SimpleNamespace(
        output_text="done", output=[], status="completed", usage=SimpleNamespace(
            input_tokens=100, output_tokens=50, total_tokens=150,
            input_tokens_details=SimpleNamespace(cached_tokens=0, cache_write_tokens=0),
        ),
    )
    vendor_requests = []

    async def events():
        yield SimpleNamespace(type="response.completed", response=reply)

    async def create(**kwargs):
        vendor_requests.append(kwargs)
        return events() if kwargs.get("stream") else reply

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    monkeypatch.setattr(openai, "_get_client", lambda *_args: client)
    monkeypatch.setattr(base, "acompletion", _litellm_acompletion)
    response = await router.chat_completion(
        [{"role": "user", "content": "hi"}], model="openai/gpt-5.4",
        max_tokens=100, api_base=api_base,
        on_content_chunk=_ignore_chunk if streaming else None,
    )
    assert len(vendor_requests) == (0 if api_base else 1)
    assert response.usage["cost_usd"] == (None if api_base else pytest.approx(0.001))


@pytest.mark.parametrize(("model", "variable", "other", "cost"), [
    ("openai/gpt-5.4", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", 0.001),
    ("anthropic/claude-sonnet-5-6", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", 0.0007),
])
def test_an_address_set_for_the_whole_server_leaves_that_vendors_calls_unpriced(
    monkeypatch, model, variable, other, cost,
):
    """The vendor's SDK takes its address from this variable when a call names none."""
    from llm.pricing import calculate_cost

    usage = {"prompt_tokens": 100, "completion_tokens": 50,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv(other, "http://127.0.0.1:8000/v1")
    assert calculate_cost(model, usage) == pytest.approx(cost)
    monkeypatch.setenv(variable, "http://127.0.0.1:8000/v1")
    assert calculate_cost(model, usage) is None


def _measured(rows: dict[str, tuple[str, int, int, int, int]]) -> dict[str, tuple[str, float | None]]:
    """Each row's Measurement outcome and dollars, through the real grouped read.

    ``rows`` is ``{id: (model, prompt, completion, cache_write, cache_read)}``.
    """
    from core.measurement_pricing import classify_usage_rows, grouped_usage_sql
    from infra.database import get_db

    db = get_db()
    try:
        for row_id, (model, *counts) in rows.items():
            db.execute(
                "INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,"
                "cache_creation_tokens,cache_read_tokens,total_tokens,source,created_at) "
                "VALUES (?,'thread',?,?,?,?,?,?,'conversation','2026-09-22T12:00:00Z')",
                (row_id, model, *counts, sum(counts)),
            )
        db.commit()
        shapes = db.execute(grouped_usage_sql({"row": "u.id"}, "llm_usage u")).fetchall()
    finally:
        db.close()
    return {
        row["row"]: (row["outcome"], row["dollars"])
        for row in classify_usage_rows([dict(shape) for shape in shapes], {})
    }


def _priced(dollars: float) -> tuple[str, object]:
    return ("priced", pytest.approx(dollars))


def test_measurement_prices_own_key_rows_from_the_call_time_rates(monkeypatch, isolated_db):
    import litellm

    from llm.pricing import calculate_cost

    monkeypatch.setattr(litellm, "model_cost", {
        "map-only": _map_entry(
            "openai", input_cost_per_token=2e-06, output_cost_per_token=1e-05,
            cache_creation_input_token_cost=2e-06,
        ),
    })
    measured = _measured({
        "anthropic": ("anthropic/claude-sonnet-5-6", 1000, 500, 0, 0),
        "openai": ("openai/gpt-5.4", 1000, 500, 0, 0),
        "map": ("openai/map-only", 1000, 500, 0, 0),
        "neither": ("openai/not-listed-anywhere", 1000, 500, 0, 0),
        "cached": ("anthropic/claude-sonnet-5-6", 1000, 500, 0, 3000),
    })
    # 1,000 input + 500 output + 0 written + 0 cached, per million:
    # claude-sonnet-5-6: 1,000 x $2 + 500 x $10 = $0.007.
    # gpt-5.4: 1,000 x $2.50 + 500 x $15 = $0.01.
    # map-only: 1,000 x $2 + 500 x $10 = $0.007.
    assert measured == {
        "anthropic": _priced(0.007), "openai": _priced(0.01), "map": _priced(0.007),
        "neither": ("no_list_price", None),
        # Which stored cache counts may be priced is unchanged.
        "cached": ("contract_unproven", None),
    }
    usage = {"prompt_tokens": 1000, "completion_tokens": 500,
             "cache_creation_tokens": 0, "cache_read_tokens": 0}
    assert calculate_cost("anthropic/claude-sonnet-5-6", usage) == pytest.approx(0.007)
    assert calculate_cost("openai/gpt-5.4", usage) == pytest.approx(0.01)
    assert calculate_cost("openai/map-only", usage) == pytest.approx(0.007)


def test_a_row_is_unproven_when_its_tier_can_reach_past_the_models_bound(monkeypatch, isolated_db):
    import litellm

    def bounded(bound: str) -> dict:
        return _map_entry("anthropic", **{
            "input_cost_per_token": 2e-06, "output_cost_per_token": 1e-05,
            f"input_cost_per_token_above_{bound}": 4e-06,
            f"output_cost_per_token_above_{bound}": 2e-05,
        })

    monkeypatch.setattr(litellm, "model_cost", {
        "bound-200k": bounded("200k_tokens"), "bound-32k": bounded("32k_tokens"),
    })
    measured = _measured({
        "90k": ("anthropic/bound-200k", 90_000, 0, 0, 0),
        "150k": ("anthropic/bound-200k", 150_000, 0, 0, 0),
        "250k": ("anthropic/bound-200k", 250_000, 0, 0, 0),
        "300k": ("anthropic/bound-200k", 300_000, 0, 0, 0),
        # Even the lowest tier reaches past a bound under the smallest one.
        "under-32k": ("anthropic/bound-32k", 1_000, 0, 0, 0),
        "at-272k": ("openai/gpt-5.4", 272_000, 0, 0, 0),
        "over-272k": ("openai/gpt-5.4", 272_001, 0, 0, 0),
    })
    unproven = ("context_tier_unproven", None)
    assert measured == {
        # 90,000 input + 0 output + 0 written + 0 cached: 90,000 x $2 per million.
        "90k": _priced(0.18),
        "150k": unproven, "250k": unproven, "300k": unproven, "under-32k": unproven,
        # 272,000 input + 0 output + 0 written + 0 cached: 272,000 x $2.50 per million.
        "at-272k": _priced(0.68), "over-272k": unproven,
    }


def test_an_openai_row_that_may_hide_writes_in_its_prompt_stays_unproven(monkeypatch, isolated_db):
    import litellm

    base = {"input_cost_per_token": 2e-06, "output_cost_per_token": 1e-05}
    monkeypatch.setattr(litellm, "model_cost", {
        "no-write-rate": _map_entry("openai", **base),
        # Writes cost the input rate below the bound and more above it.
        "long-writes-differ": _map_entry("openai", **base, **{
            "cache_creation_input_token_cost": 2e-06,
            "input_cost_per_token_above_272k_tokens": 4e-06,
            "output_cost_per_token_above_272k_tokens": 2e-05,
            "cache_creation_input_token_cost_above_272k_tokens": 5e-06,
        }),
    })
    measured = _measured({
        "apart": ("openai/gpt-5.6-sol", 1000, 500, 0, 0),
        "same": ("openai/gpt-5.4", 1000, 500, 0, 0),
        "unlisted": ("openai/no-write-rate", 1000, 500, 0, 0),
        "long": ("openai/long-writes-differ", 1000, 500, 0, 0),
        # Anthropic reports its writes outside the prompt, so a zero is a zero.
        "anthropic": ("anthropic/claude-sonnet-5-6", 1000, 500, 0, 0),
    })
    hidden = ("contract_unproven", None)
    assert measured == {
        "apart": hidden, "unlisted": hidden, "long": hidden,
        # 1,000 input + 500 output + 0 written + 0 cached, per million:
        # gpt-5.4: 1,000 x $2.50 + 500 x $15; sonnet: 1,000 x $2 + 500 x $10.
        "same": _priced(0.01), "anthropic": _priced(0.007),
    }


def test_one_read_prices_every_row_from_one_map(monkeypatch):
    """The map is replaced in the middle of a read: only the next read sees it."""
    import litellm

    from core import measurement_pricing

    def entry(input_rate: float) -> dict:
        return _map_entry(
            "anthropic", input_cost_per_token=input_rate, output_cost_per_token=1e-05)

    first_map = {"one": entry(2e-06), "two": entry(2e-06)}
    second_map = {"one": entry(4e-06), "two": entry(4e-06)}
    monkeypatch.setattr(litellm, "model_cost", first_map)
    real_price = measurement_pricing.api_equivalent

    def replace_the_map_then_price(*args, **kwargs):
        litellm.model_cost = second_map
        return real_price(*args, **kwargs)

    monkeypatch.setattr(measurement_pricing, "api_equivalent", replace_the_map_then_price)
    rows = [
        {"model": f"anthropic/{name}", "admission": "ok", "input_tier": "short_bound",
         "idle_hours": 0, "cache_creation_1h_tokens": 0, "prompt_tokens": 1000,
         "completion_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0}
        for name in ("one", "two")
    ]
    first = measurement_pricing.classify_usage_rows(rows, {})
    second = measurement_pricing.classify_usage_rows(rows, {})
    # 1,000 input + 0 output + 0 written + 0 cached: x $2, then x $4, per million.
    assert [row["dollars"] for row in first] == [pytest.approx(0.002)] * 2
    assert [row["dollars"] for row in second] == [pytest.approx(0.004)] * 2


def test_the_stored_charge_prices_a_new_calls_writes_at_the_write_rate(isolated_db):
    from infra.database import get_db
    from infra.llm_usage import record_llm_usage
    from llm.providers.openai_translation import _parse_responses_response

    response = _parse_responses_response(
        _responses_reply(cached=4_000, written=7_000), "openai/gpt-5.6-sol")
    record_llm_usage("thread", "openai/gpt-5.6-sol", response.usage)
    db = get_db()
    try:
        stored = db.execute("SELECT cost_usd FROM llm_usage").fetchone()[0]
    finally:
        db.close()
    # 12,000 input of which 4,000 cached and 7,000 written, 500 output:
    # 1,000 x $5 + 4,000 x $0.50 + 7,000 x $6.25 + 500 x $30, per million.
    assert stored == pytest.approx(0.06575)
