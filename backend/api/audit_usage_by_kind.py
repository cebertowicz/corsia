"""Model usage per kind of work, over the hourly summary the Measurement reads share."""

from __future__ import annotations

import sqlite3

from api.audit_kinds import KIND_CASE
from api.measurement_token_sql import ROLLUP_TOKEN_CLASS_SQL
from api.usage_rollup import rollup_bound, usage_source
from core.cost_identity import IDENTITY_GROUP, IdentityResolver, identity_columns, identity_join
from core.measurement_pricing import classify_usage_rows, endpoint_listings
from core.measurement_token_contract import TOKEN_BUCKETS
from infra.measurement_starts import source_first_row_sql
from llm.pricing import is_local_model


def read_usage_by_kind(db: sqlite3.Connection, user_id: str, since: str, until: str,
                       limit: int) -> list[dict]:
    """Return one row per kind of work for the caller's owned threads.

    Checkpoint cost is one kind. Dollars are API-equivalent, priced as Measurement
    prices the same rows: by the model the call's turn ran, never the raw selector
    an alias row records. Local calls carry no price on purpose and are not
    counted as unpriced, while every other unpriced group is, including an
    External endpoint with no list rate: it may bill, so its charge is unknown.
    ``cache_write_1h`` is the part of ``cache_write`` recorded as kept 1 hour. It is
    None, not 0, for a window that ends before any call recorded that part.
    """
    token_classes = dict(ROLLUP_TOKEN_CLASS_SQL)
    token_sums = ", ".join(
        ["coalesce(sum(u.records),0) AS records"] +
        [f"coalesce(sum(u.{bucket}),0) AS {bucket}" for bucket in TOKEN_BUCKETS] +
        ["coalesce(sum(u.cache_creation_1h_tokens),0) AS cache_creation_1h_tokens"] +
        [f"coalesce({token_classes[name]},0) AS {alias}" for name, alias in
         (("input", "prompt"), ("output", "completion"),
          ("cache_write", "cache_write"), ("cache_read", "cache_read"))]
    )
    from_ts, to_ts = since[:13], until[:13]
    params = {"user_id": user_id, "from_ts": from_ts, "to_ts": to_ts,
              "rollup_through": rollup_bound(db, from_ts, to_ts)}
    # Current thread state includes archived threads; missing threads are excluded.
    # Calls are grouped on what classifies them first, so the context manifest
    # joins onto those few groups instead of onto every summary row.
    shape = "u.model,u.context_manifest_id,u.admission,u.input_tier,u.idle_hours"
    summed = ",".join(f"sum(u.{column}) AS {column}" for column in (
        "records", *TOKEN_BUCKETS, "fresh_tokens", "cache_creation_1h_tokens"))
    shapes_sql = (
        "WITH user_threads AS (SELECT id FROM threads WHERE user_id=:user_id), "
        f"scoped AS (SELECT {KIND_CASE} AS kind,{shape},{summed} "
        f"FROM {usage_source('user_threads', wide_scope=True)} u JOIN threads t ON t.id=u.thread_id "
        f"GROUP BY 1,{shape}) "
        f"SELECT u.kind AS kind,{identity_columns('u')},u.admission AS admission,"
        f"u.input_tier AS input_tier,u.idle_hours AS idle_hours,{token_sums} "
        f"FROM scoped u {identity_join('u')} GROUP BY kind,{IDENTITY_GROUP},admission,input_tier,idle_hours"
    )
    shapes = [dict(row) for row in db.execute(shapes_sql, params).fetchall()]
    resolve = IdentityResolver(db)
    for row in shapes:
        row["model"] = resolve(row).key
    classified = classify_usage_rows(shapes, endpoint_listings(db))
    split_from = db.execute(source_first_row_sql("cache_write_split")).fetchone()[0]
    split_recorded = split_from is not None and split_from[:13] < to_ts
    kinds: dict[str, dict] = {}
    for row in classified:
        acc = kinds.setdefault(row["kind"], {
            "kind": row["kind"], "calls": 0, "prompt": 0, "completion": 0,
            "cache_write": 0, "cache_creation_1h_tokens": 0, "cache_read": 0, "dollars": 0.0, "priced": False,
            "unpriced_calls": 0,
        })
        acc["calls"] += row["records"]
        for column in ("prompt", "completion", "cache_write", "cache_creation_1h_tokens", "cache_read"):
            acc[column] += row[column]
        if row["outcome"] == "priced":
            acc["dollars"] += row["dollars"]
            acc["priced"] = True
        elif not is_local_model(row["model"]):
            acc["unpriced_calls"] += row["records"]
    rows = [{
        "kind": acc["kind"], "calls": acc["calls"], "prompt": acc["prompt"],
        "completion": acc["completion"], "cache_write": acc["cache_write"],
        "cache_write_1h": acc["cache_creation_1h_tokens"] if split_recorded else None,
        "cache_read": acc["cache_read"],
        "dollars": acc["dollars"] if acc["priced"] else None,
        "unpriced_calls": acc["unpriced_calls"],
    } for acc in (kinds[kind] for kind in sorted(kinds))]
    return rows[:limit]
