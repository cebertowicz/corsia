"""Measurement's row pricing: which ledger rows may be priced, and at what API-equivalent price.

The admission, input-tier and idle-hours SQL classify each ``llm_usage`` row;
``grouped_usage_sql`` groups a row source on what classifies it; ``classify_usage_rows``
prices each group with ``llm.api_equivalent`` or names why it has no price. Measurement's
Cost, Models and External actual reads and the plan cost reads all price through here, so
one row has one API-equivalent price wherever it is shown. Nothing here reads or writes
``llm_usage.cost_usd``, the call-time charge Spend shows.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

import litellm

from core.cost_identity import IDENTITY_GROUP, identity_columns, identity_join
from core.measurement_token_contract import TOKEN_BUCKETS, buckets_reported_sql, contract_proven_sql, total_agrees_sql
from infra.node_usage_schema import NODE_GROUPS_TABLE
from llm.api_equivalent import (
    api_equivalent, has_unpublished_cache_rate, is_not_api_priced, long_context_bound, price_identity,
    writes_may_hide_in_prompt,
)
from llm.list_prices import LIST_PRICES, LONG_CONTEXT_BOUNDS, listing_for_host
from llm.network_endpoints import is_cloud_server

# Each published long-context boundary is based on an individual call's input,
# not its output or a period's aggregate. A row is tiered by the largest bound
# its input exceeds ('over_<bound>', else 'short_bound'), so one split serves
# every identity's own bound. A row within an identity's bound is safe even if it
# combines usage records; above it, opaque receipts cannot prove the tier.
_TIER_PREFIX = "over_"


def input_tier_sql(alias: str) -> str:
    """The input tier of the ``llm_usage`` row named ``alias`` (``u`` in reads, ``NEW``/``OLD`` in triggers)."""
    call_input = f"{alias}.prompt_tokens+{alias}.cache_creation_tokens+{alias}.cache_read_tokens"
    cases = " ".join(f"WHEN {call_input}>{bound} THEN '{_TIER_PREFIX}{bound}'" for bound in LONG_CONTEXT_BOUNDS)
    return f"CASE {cases} ELSE 'short_bound' END" if cases else "'short_bound'"


INPUT_TIER_SQL = input_tier_sql("u")


def _above_long_context_bound(input_tier: str, model: str, listing: str | None,
                              model_map: Mapping[str, Any]) -> bool:
    """Whether a row's input tier can reach past the identity's own long-context bound.

    A model priced from the map may have a bound that is not one of the stored
    tiers' edges, so the tier's upper end decides: the next larger edge, or no
    limit above the largest.
    """
    bound = long_context_bound(model, listing, model_map)
    floor = int(input_tier.removeprefix(_TIER_PREFIX)) if input_tier.startswith(_TIER_PREFIX) else 0
    ceiling = min((edge for edge in LONG_CONTEXT_BOUNDS if edge > floor), default=float("inf"))
    return bound is not None and ceiling > bound


# Providers with a published idle-hours vector bill by the call's own time, so
# the hour is read per row, in UTC, before aggregation, against the window of
# the price entries for the External identity the row served. The row's list is
# resolved later, so every list carrying an identity must share its window.
_IDLE_WINDOWS = {price.model: price.idle_utc_hours for price in LIST_PRICES if price.idle_utc_hours is not None}
if any(price.idle_utc_hours not in (None, _IDLE_WINDOWS.get(price.model)) for price in LIST_PRICES):
    raise ValueError("one identity has different idle-hours windows on different lists")


def idle_hours_sql(alias: str) -> str:
    """1 when the ``llm_usage`` row named ``alias`` falls in its identity's idle-hours window, else 0."""
    hour = f"CAST(substr({alias}.created_at,12,2) AS INTEGER)"
    cases = " ".join(
        f"WHEN COALESCE({alias}.model,'') LIKE 'external@%' AND substr({alias}.model,instr({alias}.model,'/')+1)='{model}' "
        f"AND {hour}>={start} AND {hour}<{end} THEN 1"
        for model, (start, end) in _IDLE_WINDOWS.items()
    )
    return f"CASE {cases} ELSE 0 END" if cases else "0"


IDLE_HOURS_SQL = idle_hours_sql("u")

# Which rows may be priced. A row is priceable only when every disjoint bucket was
# reported (typeof proves non-NULL, whole and not a blob) and any recorded total
# agrees with them. Cache tokens additionally need the writer's token contract:
# the ledger keeps no per-row contract marker, so the recorded source is the only
# evidence, and it must agree with the model's harness prefix. Claude Code rows
# were always written disjoint (#1215). More Claude Code writers have kept
# Anthropic's disjoint buckets since their first ledger row: source 'checkpoint'
# began with #1764 (2026-09-15), whose Claude Code rows are
# ``from_anthropic(...).ledger_row()`` in ``core.fork_cc_io``; the fork-call
# sources 'artifact_review' and 'comment_side_run' take the same fork capture
# (``core.fork_cc_io`` through ``core.fork_usage.bind_usage``); the
# host-access reviewer has copied the CLI's input, cache-creation and cache-read
# counts field for field since its first row (2026-07-21,
# ``llm.isolated_contract._capture_claude_telemetry``). Codex rows before the 2026-08-20
# disjoint contract (#1056) may be thread-cumulative or cache-inclusive,
# which neither a zero cache nor a matching total disproves. A Codex row is
# priced only when its id is a 24-hex receipt id: ``_receipt_id`` (turn usage,
# #1626, 2026-09-11), the checkpoint writer (#1764, 2026-09-15) and the
# fork-call writer (``infra.fork_usage.record_fork_call``, sources
# 'artifact_review' and 'comment_side_run', 24-hex since its first row) write
# that shape, all later than the contract. The checkpoint Codex path is per-call and disjoint:
# ``subagents.codex_app_server_notifications.record_usage``
# emits ``CumulativeTurnVolume.observe`` deltas as ``TokenUsage.ledger_row()``, and
# ``core.fork_codex_result.CodexForkCapture.publish_calls`` writes each
# one. Direct writes use ``uuid4()[:12]`` (hyphenated, so never 24 hex). The
# host-access reviewer's Codex rows always recorded cache creation NULL, as
# Codex reports no cache-creation count (``infra.provider_usage.from_codex``),
# so those rows stop at 'tokens_unreported' above; a reviewer Codex row with
# every bucket reported is written by ``from_codex``. The chat-title call (source
# 'thread_title') has used the reviewer's capture and conversion
# (``llm.isolated_contract.recorded_usage``) since its first row. An External conversation row
# is disjoint from 2026-09-17: the native path normalizes OpenAI-compatible
# usage into disjoint buckets in ``infra.provider_usage.from_litellm``, present in
# this repository's first commit, and the later rows carry cache reads larger
# than their prompt, impossible in the older cache-inclusive shape. Anything else
# prices only without cache, where the disjoint and cache-inclusive contracts agree.
# Evaluated as an explicit 0/1 so a NULL source or model can never reach
# ``NOT NULL`` (which is NULL, not true) and fall through to 'ok'. These are
# the same alias-aware clauses the partial source-start index uses.
def admission_sql(alias: str) -> str:
    """Whether the ``llm_usage`` row named ``alias`` may be priced ('ok'), or why not."""
    return (
        f"CASE WHEN NOT ({buckets_reported_sql(alias)}) THEN 'tokens_unreported' "
        f"WHEN NOT {total_agrees_sql(alias)} THEN 'tokens_inconsistent' "
        f"WHEN NOT {contract_proven_sql(alias)} THEN 'contract_unproven' ELSE 'ok' END"
    )


ADMISSION_SQL = admission_sql("u")


_ADMITTED = ",".join(f"SUM(CASE WHEN admission='ok' THEN {bucket} ELSE 0 END) AS {bucket}" for bucket in TOKEN_BUCKETS)
# The 1-hour cache-write count is a part of ``cache_creation_tokens``, never a
# bucket of its own: NULL counts as 0, admitted rows only, like the other sums.
ONE_HOUR_TOKENS = "cache_creation_1h_tokens"
_ADMITTED += f",SUM(CASE WHEN admission='ok' THEN {ONE_HOUR_TOKENS} ELSE 0 END) AS {ONE_HOUR_TOKENS}"


# What one group of calls carries before its identity is resolved, in order.
_SHAPE = ("model", "context_manifest_id", "admission", "input_tier", "idle_hours", "records",
          *TOKEN_BUCKETS, ONE_HOUR_TOKENS)


def _shapes_sql(source: str, leading: Mapping[str, str]) -> str:
    """The calls in ``source`` grouped on ``leading`` and on what classifies them, with counts and token sums."""
    selected = "".join(f"{expression} AS {name}," for name, expression in leading.items())
    grouped = "".join(f"{expression}," for expression in leading.values())
    sums = ",".join(f"SUM(u.{bucket}) AS {bucket}" for bucket in TOKEN_BUCKETS)
    sums += f",SUM(COALESCE(u.{ONE_HOUR_TOKENS},0)) AS {ONE_HOUR_TOKENS}"
    return f"""
        SELECT {selected}u.model AS model,u.context_manifest_id AS context_manifest_id,
          {ADMISSION_SQL} AS admission,{INPUT_TIER_SQL} AS input_tier,{IDLE_HOURS_SQL} AS idle_hours,
          COUNT(*) AS records,{sums}
        FROM {source}
        GROUP BY {grouped}u.model,u.context_manifest_id,admission,input_tier,idle_hours
    """


def _classified_sql(names: Collection[str], shapes: str) -> str:
    """``shapes`` (columns ``names`` plus ``_SHAPE``) with their manifest identity, summed per key and class.

    One key's calls may arrive split across several ``shapes`` rows; the sums add them. Only admitted
    token sums are kept."""
    keys = ",".join(names)
    carried = ",".join(f"g.{name} AS {name}" for name in names)
    classes = ",".join(f"g.{name} AS {name}" for name in
                       ("admission", "input_tier", "idle_hours", "records", *TOKEN_BUCKETS, ONE_HOUR_TOKENS))
    return f"""
        SELECT {keys},{IDENTITY_GROUP},admission,input_tier,idle_hours,SUM(records) AS records,{_ADMITTED}
        FROM (
          SELECT {carried},{identity_columns("g")},{classes}
          FROM ({shapes}) g {identity_join("g")}
        )
        GROUP BY {keys},{IDENTITY_GROUP},admission,input_tier,idle_hours
    """


def grouped_usage_sql(keys: Mapping[str, str], source: str) -> str:
    """The grouped, classifiable usage read over ``source``: the shape ``classify_usage_rows`` prices.

    One row per ``keys`` value and classifying shape (``IDENTITY_GROUP``, admission, input tier,
    idle hours), with its retained-record count and admitted token sums. ``keys`` maps each output
    column to its expression; ``source`` is the FROM clause, with any join or WHERE, whose
    ``llm_usage`` alias is ``u``. Calls are grouped on what classifies them first, and the context
    manifest is joined afterwards, onto those few groups instead of onto every call.
    """
    return _classified_sql(list(keys), _shapes_sql(source, keys))


def _stored_shapes_sql(source: str, leading: Mapping[str, str]) -> str:
    """``_shapes_sql``'s columns read from stored node groups (``infra.node_usage_schema``, alias ``g``).

    The stored groups were classified at write by the same admission, tier and idle-hours SQL, and
    hold admitted sums only, which is all ``_classified_sql`` keeps.
    """
    selected = "".join(f"{expression} AS {name}," for name, expression in leading.items())
    grouped = "".join(f"{expression}," for expression in leading.values())
    sums = ",".join(f"SUM(g.{bucket}) AS {bucket}" for bucket in TOKEN_BUCKETS)
    sums += f",SUM(g.{ONE_HOUR_TOKENS}) AS {ONE_HOUR_TOKENS}"
    return f"""
        SELECT {selected}g.model AS model,g.context_manifest_id AS context_manifest_id,
          g.admission AS admission,g.input_tier AS input_tier,g.idle_hours AS idle_hours,
          SUM(g.records) AS records,{sums}
        FROM {source}
        GROUP BY {grouped}g.model,g.context_manifest_id,g.admission,g.input_tier,g.idle_hours
    """


def grouped_stored_sql(keys: Mapping[str, str], source: str) -> str:
    """``grouped_usage_sql`` over stored node groups: ``source`` is a FROM clause whose
    ``llm_usage_node_groups`` alias is ``g``, and ``keys`` read its columns. Same rows, same order."""
    return _classified_sql(list(keys), _stored_shapes_sql(source, keys))


def grouped_usage_per_row_sql(
    keys: Mapping[str, str], rows: str, calls: str, stored: tuple[str, str] | None = None,
) -> str:
    """The rows of ``grouped_usage_sql(keys, f"{rows} JOIN llm_usage u ON {calls}")``, grouped one row at a time.

    ``rows`` is a FROM clause the ``keys`` expressions read; ``calls`` picks each of its rows' calls from
    ``llm_usage u``. A single grouping sorts every call the rows reach at once, which spills to disk once
    they number in the millions; here each row's calls are classified and grouped on their own, packed
    into one JSON value, and only those few groups are regrouped. The packing is exact for what is
    kept: text, NULL and integers round-trip, and the token sums kept are admitted ones, which
    admission proves are integers; an unadmitted group's sums are dropped by ``_classified_sql``.
    """
    packed = ",".join(_SHAPE)
    unpacked = ",".join(f"json_extract(j.value,'$[{index}]') AS {name}" for index, name in enumerate(_SHAPE))
    selected = ",".join(f"{expression} AS {name}" for name, expression in keys.items())
    groups = f"""
          SELECT json_group_array(json_array({packed})) FROM ({_shapes_sql(f"llm_usage u WHERE {calls}", {})})
        """
    if stored is not None:
        # ``stored``: the stored groups' WHERE for one row (alias ``g``), and when they hold exactly its calls.
        picks, exact = stored
        from_groups = _stored_shapes_sql(f"{NODE_GROUPS_TABLE} g WHERE {picks}", {})
        groups = (f"CASE WHEN {exact} THEN (SELECT json_group_array(json_array({packed})) FROM ({from_groups})) "
                  f"ELSE ({groups}) END")
    return _classified_sql(list(keys), f"""
        SELECT {selected},{unpacked}
        FROM {rows}, json_each(({groups})) j
    """)


def endpoint_listings(db) -> dict[str, str]:
    """The regional price list of each External server whose public endpoint is a listed cloud host."""
    servers: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for row in db.execute(
        "SELECT s.id, s.kind, e.host, e.kind AS endpoint_kind FROM network_servers s "
        "JOIN network_server_endpoints e ON e.server_id = s.id WHERE s.kind = 'external'"
    ).fetchall():
        servers.setdefault(str(row["id"]), (str(row["kind"]), []))[1].append(
            {"host": str(row["host"]), "kind": row["endpoint_kind"]})
    listings: dict[str, str] = {}
    for server_id, (kind, endpoints) in servers.items():
        found = {listing_for_host(e["host"]) for e in endpoints if e["kind"] == "public"} - {None}
        if is_cloud_server(kind, endpoints) and len(found) == 1:
            listings[server_id] = str(found.pop())
    return listings


def endpoint_listing(model: str, listings: Mapping[str, str]) -> str | None:
    harness = model.partition("/")[0]
    return listings.get(harness.removeprefix("external@")) if harness.startswith("external@") else None


def is_unpriced(model: str, listings: Mapping[str, str]) -> bool:
    """Whether the model can never carry a public API price: local, or an External
    endpoint whose served identity the regional list does not carry.

    The one "has no API price" rule. ``classify_usage_rows`` prices through it,
    and any read that judges whether a call's dollars could still be unknown
    (a plan's usage-recording failures and unmeasured turns) asks it too, so a
    model is never priced one way and judged another.
    """
    return is_not_api_priced(model, endpoint_listing(model, listings))


def _refusal(row: Mapping[str, Any], model: str, listing: str | None,
             model_map: Mapping[str, Any]) -> str | None:
    """Why a grouped shape can't be priced, before any rate is applied, or None."""
    if price_identity(model, listing, model_map) is None:
        return "no_list_price"
    if row["admission"] != "ok":
        return row["admission"]
    if writes_may_hide_in_prompt(model, model_map):
        return "contract_unproven"
    if _above_long_context_bound(str(row["input_tier"]), model, listing, model_map):
        return "context_tier_unproven"
    return None


def classify_usage_rows(rows: list[dict[str, Any]], listings: Mapping[str, str]) -> list[dict[str, Any]]:
    """Attach dollars, or the reason there are none, to each grouped ledger shape.

    ``listings`` is ``endpoint_listings``: an External row prices only when its
    server is a listed cloud endpoint whose regional list carries its served identity.
    """
    # LiteLLM's map is replaced while the app runs: one read prices from one map.
    model_map = litellm.model_cost
    classified: list[dict[str, Any]] = []
    for row in rows:
        one_hour = int(row["cache_creation_1h_tokens"] or 0)
        model = str(row["model"] or "")
        if is_unpriced(model, listings):
            classified.append({**row, "outcome": "not_api_priced", "dollars": None})
            continue
        listing = endpoint_listing(model, listings)
        reason = _refusal(row, model, listing, model_map)
        idle_hours = bool(row.get("idle_hours"))
        buckets = tuple(int(row[bucket]) for bucket in TOKEN_BUCKETS)
        dollars = None if reason else api_equivalent(
            model, *buckets, one_hour_cache_write=one_hour, idle_hours=idle_hours, listing=listing,
            model_map=model_map)
        if dollars is None and reason is None:
            reason = ("cache_rate_unpublished" if has_unpublished_cache_rate(
                model, buckets[2], buckets[3], one_hour_cache_write=one_hour,
                idle_hours=idle_hours, listing=listing, model_map=model_map) else "no_list_price")
        classified.append({
            **row, "outcome": reason or "priced", "dollars": dollars,
        })
    return classified
