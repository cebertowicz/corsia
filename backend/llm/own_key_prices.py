"""The price of a call made on a person's own Anthropic or OpenAI key.

One public function, ``own_key_price``, answers from two sources and no
others: the maintained public list (``llm.list_prices.LIST_PRICES``) first,
then LiteLLM's model map (``litellm.model_cost``, bundled with the app and
replaced once shortly after startup by ``llm.live_cost_map``). It does no
database, file or network work.

A model comes whole from one source: a rate missing from the maintained
list is never filled from the map. A rate that is missing, not a finite
number, or zero or less is unknown, and without an input or an output rate
the model has no price at all, so an amount is either right or unknown --
never zero for a used count that has no rate.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

import litellm

from llm.list_prices import LIST_PRICES, ListPrice

_OWN_KEY_PROVIDERS = frozenset({"anthropic", "openai"})

# LiteLLM's map rate fields, all dollars per token. The long-context rates
# carry an ``_above_<N>k_tokens`` suffix on the same base names, and the
# 1-hour cache write is the write rate's own ``_above_1hr`` field. The
# ``_priority``, ``_flex`` and ``_batches`` fields are service tiers, not
# the standard rate, and are never read.
_INPUT = "input_cost_per_token"
_OUTPUT = "output_cost_per_token"
_CACHE_WRITE = "cache_creation_input_token_cost"
_ONE_HOUR_CACHE_WRITE = "cache_creation_input_token_cost_above_1hr"
_CACHE_READ = "cache_read_input_token_cost"
_LONG_BOUND = re.compile(
    r"(?:input_cost_per_token|output_cost_per_token|cache_creation_input_token_cost"
    r"|cache_read_input_token_cost)_above_(\d+)k_tokens$"
)

# The maintained list's own-key identities: the exact model, no listing.
_LISTED: dict[str, ListPrice] = {
    price.model: price for price in LIST_PRICES if price.listing is None
}

# LiteLLM's map is replaced once, shortly after startup, so prices built
# from it are kept for exactly the map object they were built from; a
# replaced map is rebuilt on the next read.
_built: tuple[Any, dict[tuple[str, str], ListPrice | None]] | None = None

# Where the map comes from; it carries no checked date, so its prices carry none.
_LITELLM_MAP_SOURCE: str = litellm.model_cost_map_url


def own_key_price(model: str, model_map: Mapping[str, Any] | None = None) -> ListPrice | None:
    """The published price a call on the person's own key bills at, or None.

    Answers only for ``anthropic/<id>`` and ``openai/<id>`` selectors. The
    maintained list wins when it carries the exact id with no listing;
    otherwise LiteLLM's map is read -- the entry ``<id>``, else
    ``<provider>/<id>``, and only when its ``litellm_provider`` is that
    provider. No prefixes, dates or similar names match. A read that prices
    many rows passes the ``model_map`` it took once; otherwise the current
    map is read.
    """
    provider, slash, model_id = model.partition("/")
    if not slash or provider not in _OWN_KEY_PROVIDERS or not model_id:
        return None
    listed = _LISTED.get(model_id)
    if listed is not None:
        return listed
    return _map_price(litellm.model_cost if model_map is None else model_map, provider, model_id)


def _map_price(model_map: Mapping[str, Any], provider: str, model_id: str) -> ListPrice | None:
    """Build once per map object; another map is rebuilt on its first read."""
    global _built
    cache = _built
    if cache is None or cache[0] is not model_map:
        cache = _built = (model_map, {})
    built = cache[1]
    key = (provider, model_id)
    if key not in built:
        built[key] = _price_from_map(model_map, provider, model_id)
    return built[key]


def _price_from_map(model_map: Mapping[str, Any], provider: str,
                    model_id: str) -> ListPrice | None:
    entry = model_map.get(model_id)
    if entry is None:
        entry = model_map.get(f"{provider}/{model_id}")
    if not isinstance(entry, Mapping) or entry.get("litellm_provider") != provider:
        return None
    input_rate = _rate(entry, _INPUT)
    output_rate = _rate(entry, _OUTPUT)
    if input_rate is None or output_rate is None:
        return None

    # The long-context bound comes from the field names. More than one
    # distinct bound means no single long vector, so the model has no price.
    bounds = set()
    for field in entry:
        match = _LONG_BOUND.fullmatch(field)
        if match is not None:
            bounds.add(match.group(1))
    if len(bounds) > 1:
        return None
    digits = bounds.pop() if bounds else None
    bound = int(digits) * 1000 if digits is not None else None

    def long_rate(base: str) -> float | None:
        # A long rate that is missing stays unknown, so a long call that
        # uses it is unknown rather than priced at the standard rate.
        return None if digits is None else _rate(entry, f"{base}_above_{digits}k_tokens")

    return ListPrice(
        model=model_id,
        input_per_million=input_rate,
        cache_write_per_million=_rate(entry, _CACHE_WRITE),
        cache_read_per_million=_rate(entry, _CACHE_READ),
        output_per_million=output_rate,
        source_url=_LITELLM_MAP_SOURCE,
        checked_date="",
        long_input_per_million=long_rate(_INPUT),
        long_cache_write_per_million=long_rate(_CACHE_WRITE),
        long_cache_read_per_million=long_rate(_CACHE_READ),
        long_output_per_million=long_rate(_OUTPUT),
        long_context_above_input_tokens=bound,
        one_hour_cache_write_per_million=_rate(entry, _ONE_HOUR_CACHE_WRITE),
        provider=provider,
    )


def _rate(entry: Mapping[str, Any], field: str) -> float | None:
    """A map rate in dollars per million tokens, or None when unknown.

    A rate that is missing, not a finite number, or zero or less is unknown:
    a zero rate would store a used count as free.
    """
    value = entry.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value) * 1_000_000
