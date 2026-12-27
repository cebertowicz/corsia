"""Model pricing and canonical durable-write cost policy."""

from __future__ import annotations

import os

from infra.cache_write_split import nonnegative_count
from llm.list_prices import price_buckets
from llm.own_key_prices import own_key_price
from llm.resolution import Harness

_LOCAL_PREFIX = "omlx@"          # oMLX (the managed engine)
_EXTERNAL_PREFIX = "external@"   # External providers (user-owned endpoints)
_SUBSCRIPTION_HARNESSES: frozenset[Harness] = frozenset({"claude-code", "codex"})
_HISTORICAL_SUBSCRIPTION_SOURCES = frozenset({
    "external_harness:claude-code",
    "external_harness:codex",
})
_HISTORICAL_SUBSCRIPTION_MODEL_PREFIXES = ("claude-code/", "codex/")


def is_subscription_usage(harness: Harness | None) -> bool:
    """Whether this resolved harness has no per-call subscription charge."""
    return harness in _SUBSCRIPTION_HARNESSES


def is_historical_subscription_usage(model: str | None, source: str | None) -> bool:
    """Classify persisted subscription evidence without resolving current catalog state.

    Canonical historical model identities are sufficient on their own. A prior
    external-harness source is also durable evidence when a row stored only its
    provider transport alias.
    """
    return bool(
        (model and model.startswith(_HISTORICAL_SUBSCRIPTION_MODEL_PREFIXES))
        or source in _HISTORICAL_SUBSCRIPTION_SOURCES
    )


def is_local_model(model: str | None) -> bool:
    """True if ``model`` is served by the managed engine (oMLX): never billed.

    The cost-classification predicate for ``local`` (zero dollars, intentional).
    External endpoints are not local: they may front a paid cloud API, so their
    charge is unknown until the endpoint is marked (see ``is_external_model``).
    """
    return model is not None and model.startswith(_LOCAL_PREFIX)


def is_external_model(model: str | None) -> bool:
    """True if ``model`` is served by a user-added External endpoint."""
    return model is not None and model.startswith(_EXTERNAL_PREFIX)


def recorded_cost(
    model: str,
    usage,
    *,
    harness: Harness | None = None,
) -> float | None:
    """Retain chargeable call-time dollars for the canonical usage ledger.

    Subscription harnesses have no per-call charge, while the selected local
    model is intentionally free. External endpoints report no charge on the
    wire, so the charge is unknown (NULL) and classified at read time from the
    billing set on the endpoint. Local requests use an OpenAI wire alias, so the
    ledger caller supplies the selected catalog model. Never reprice cloud usage.
    """
    if is_subscription_usage(harness) or is_external_model(model):
        return None
    return 0.0 if is_local_model(model) else usage.get("cost_usd")


def _server_redirects(model: str) -> bool:
    """Whether this server sends the vendor's calls to another address.

    Each vendor's SDK reads ``OPENAI_BASE_URL`` or ``ANTHROPIC_BASE_URL``
    when a call names no address of its own.
    """
    return bool(os.environ.get(f"{model.partition('/')[0].upper()}_BASE_URL"))


def calculate_cost(
    model: str,
    usage: dict,
) -> float | None:
    """Calculate a live call's charge, intentional local zero, or unknown.

    An own-key call (``anthropic/``, ``openai/``) prices at its published
    rates through ``llm.own_key_prices``, with no database, file or network
    work; any other cloud model has no published per-call rate, so its
    charge stays unknown. The amount is either right or unknown: never zero
    for a used count that has no rate, and no amount when the server sends
    the vendor's calls to another address.
    """
    if is_local_model(model):
        return 0.0
    if is_external_model(model) or _server_redirects(model):
        return None
    buckets = (
        "prompt_tokens", "completion_tokens", "cache_creation_tokens", "cache_read_tokens",
    )
    if any(nonnegative_count(usage.get(key)) is None for key in buckets):
        return None

    price = own_key_price(model)
    if price is None:
        return None

    # A Responses reply that did not report its cache-write count keeps the
    # written tokens inside the stored prompt. A model whose write rate
    # equals its input rate prices the same either way; any other rate --
    # different or unknown -- makes the call unknown.
    if usage.get("cache_write_unreported") and (
        price.cache_write_per_million != price.input_per_million
    ):
        return None

    # This function requires the DISJOINT contract from infra.provider_usage:
    # ``prompt_tokens`` is the uncached prompt, and no cache bucket is
    # deducted from it. That holds for the LIVE usage priced here, because
    # every live producer normalizes through that module first.
    #
    # It does NOT hold for rows stored before that contract: they carry a
    # cache-INCLUSIVE ``prompt_tokens`` beside a populated
    # ``cache_read_tokens``, so pricing one here would bill its cache
    # traffic twice.

    # The vendor's 5-minute / 1-hour write split, when it reported one.
    # Writes with no recorded split take the 5-minute rate: the direct
    # Anthropic path sends no ``ttl``.
    one_hour = usage.get("cache_creation_1h_tokens")
    if one_hour is not None:
        checked = nonnegative_count(one_hour)
        if checked is None:
            return None
        one_hour = checked
    else:
        one_hour = 0

    prompt = usage["prompt_tokens"]
    cache_write = usage["cache_creation_tokens"]
    cache_read = usage["cache_read_tokens"]
    # The long vector applies to the call's whole prompt side, above the
    # model's own bound; with no bound there is no long vector to choose.
    bound = price.long_context_above_input_tokens
    long_context = bound is not None and prompt + cache_write + cache_read > bound
    cost = price_buckets(
        price, prompt, usage["completion_tokens"], cache_write, cache_read,
        one_hour_cache_write=one_hour, long_context=long_context,
    )
    return None if cost is None else round(cost, 10)
