"""Model usage per kind of work, over the hourly summary the Measurement reads share."""

from __future__ import annotations

import sqlite3

from api.audit_agent_hours import THREAD_KIND_SQL
from api.measurement_token_sql import ROLLUP_TOKEN_CLASS_SQL
from api.usage_rollup import rollup_bound, usage_source
from core.cost_identity import IDENTITY_GROUP, IdentityResolver, identity_columns, identity_join
from core.measurement_pricing import classify_usage_rows, endpoint_listings
from core.measurement_token_contract import CLAUDE_CODE_SOURCE, CODEX_SOURCE, TOKEN_BUCKETS
from llm.pricing import is_local_model

# The sources that carry their own kind. A turn's own calls split by thread the
# way agent_hours splits kind, by the same THREAD_KIND_SQL; the chat-title call
# is its own kind; a source named by none of these lands in 'other', so a source
# added later shows up instead of being counted as someone's work. A checkpoint
# is one kind whatever thread it ran in: the trigger split needs the checkpoint
# ledger, and this read never touches it.
_TURN_OWN_SOURCES = f"'conversation','{CLAUDE_CODE_SOURCE}','{CODEX_SOURCE}'"
_KIND_CASE = (
    "CASE WHEN u.source='checkpoint' THEN 'checkpoint' "
    "WHEN u.source='artifact_review' THEN 'document_review' "
    "WHEN u.source IN ('host_access_application_review','host_access_action_review') THEN u.source "
    "WHEN u.source='thread_title' THEN 'chat_naming' "
    f"WHEN u.source IN ({_TURN_OWN_SOURCES}) THEN "
    f"{THREAD_KIND_SQL} "
    "ELSE 'other' END"
)


def read_usage_by_kind(db: sqlite3.Connection, user_id: str, since: str, until: str,
                       limit: int) -> list[dict]:
    """Return one row per kind of work for the caller's owned threads.

    Checkpoint cost is one kind. Dollars are API-equivalent, priced as Measurement
    prices the same rows: by the model the call's turn ran, never the raw selector
    an alias row records. Local calls carry no price on purpose and are not
    counted as unpriced, while every other unpriced group is, including an
    External endpoint with no list rate: it may bill, so its charge is unknown.
    """
    token_classes = dict(ROLLUP_TOKEN_CLASS_SQL)
    token_sums = ", ".join(
        ["coalesce(sum(u.records),0) AS records"] +
        [f"coalesce(sum(u.{bucket}),0) AS {bucket}" for bucket in TOKEN_BUCKETS] +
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
    summed = ",".join(f"sum(u.{column}) AS {column}" for column in ("records", *TOKEN_BUCKETS, "fresh_tokens"))
    shapes_sql = (
        "WITH user_threads AS (SELECT id FROM threads WHERE user_id=:user_id), "
        f"scoped AS (SELECT {_KIND_CASE} AS kind,{shape},{summed} "
        f"FROM {usage_source('user_threads')} u JOIN threads t ON t.id=u.thread_id "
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
    kinds: dict[str, dict] = {}
    for row in classified:
        acc = kinds.setdefault(row["kind"], {
            "kind": row["kind"], "calls": 0, "prompt": 0, "completion": 0,
            "cache_write": 0, "cache_read": 0, "dollars": 0.0, "priced": False,
            "unpriced_calls": 0,
        })
        acc["calls"] += row["records"]
        for column in ("prompt", "completion", "cache_write", "cache_read"):
            acc[column] += row[column]
        if row["outcome"] == "priced":
            acc["dollars"] += row["dollars"]
            acc["priced"] = True
        elif not is_local_model(row["model"]):
            acc["unpriced_calls"] += row["records"]
    rows = [{
        "kind": acc["kind"], "calls": acc["calls"], "prompt": acc["prompt"],
        "completion": acc["completion"], "cache_write": acc["cache_write"],
        "cache_read": acc["cache_read"],
        "dollars": acc["dollars"] if acc["priced"] else None,
        "unpriced_calls": acc["unpriced_calls"],
    } for acc in (kinds[kind] for kind in sorted(kinds))]
    return rows[:limit]
