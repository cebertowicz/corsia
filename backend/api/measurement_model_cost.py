"""Accepted-task usage and API-equivalent prices per model identity for Models.

Task grain: a model's tasks in a period are the accepted tasks settled that period
whose chain (``measurement_chain``: the task's attempts, everything delegated
under them, and sent-back predecessors) has usage on that model through first
acceptance. Its rate is the API-equivalent price of its own calls in those
chains divided by those tasks. Pricing is Cost's own
admission and classification (``ADMISSION_SQL`` / ``classify_usage_rows``)
applied to the row's resolved identity, so a call Cost cannot price stays
unknown here rather than counting as free. A task whose call failed to reach
the ledger at all is reported by ``query_recording_gaps``, the node's own
``usage_recording_failed`` events that per-node Cost reads, so its figure is
marked possibly low rather than presented as complete.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from typing import Any

from api.measurement_chain import RUN_NODES_SQL, chain_ctes
from api.measurement_prepared import CHAIN_DDL, CHAIN_TABLE
from api.measurement_queries import outcome_ctes
from api.measurement_scope import query_params, scope_cte
from core import node_usage_groups
from core.cost_identity import IDENTITY_GROUP, ModelIdentity, identity_columns, identity_join
from core.measurement_pricing import classify_usage_rows, endpoint_listings, grouped_usage_per_row_sql
from infra.packed_rows import fetch_all


# The tasks' own usage, read through the node index. ``INDEXED BY``: production never runs ANALYZE, and with no
# statistics the planner drives this join from each plan owner's whole usage history (``idx_llm_usage_session``)
# and filters to the tasks afterwards, so the read grew with every call the install ever recorded instead of with
# the tasks asked for. Each task's calls are summed on their own and packed into one JSON value, so the final
# grouping sorts those few sums instead of every call (millions at all-projects scope, a sort that spills to disk).
# ``:ids`` holds distinct ids (``json_ids``). The token columns are INTEGER and ``fresh`` an integer sum, which
# JSON carries exactly.
#
# The index is the covering one (migration 226 -> 227), named here because it must be: through the narrow
# ``idx_llm_usage_plan_node`` every match is fetched from the ledger by rowid for its model, manifest, tokens and
# the plan and thread ids this join tests, and a task's calls sit scattered through it. Measured on a census-sized
# copy, that fetch read 1,006,816 KB from the device for a 13 KB reply — 73% of the whole read; the
# covering index reads 54,144 KB and returns the same rows. The partial ``WHERE plan_node_id IS NOT NULL``
# is the same term the query's equality proves, so the plan is exact.
MODEL_GROUPS_SQL = f"""
    SELECT node_id,{IDENTITY_GROUP},SUM(fresh) AS fresh FROM (
      SELECT g.node_id AS node_id,{identity_columns("g")},g.fresh AS fresh FROM (
        SELECT n.value AS node_id,json_extract(k.value,'$[0]') AS model,
          json_extract(k.value,'$[1]') AS context_manifest_id,json_extract(k.value,'$[2]') AS fresh
        FROM json_each(:ids) n, json_each((
          SELECT json_group_array(json_array(model,context_manifest_id,fresh)) FROM (
            SELECT u.model AS model,u.context_manifest_id AS context_manifest_id,
              SUM(COALESCE(u.prompt_tokens,0)+COALESCE(u.completion_tokens,0)+COALESCE(u.cache_creation_tokens,0)) AS fresh
            FROM llm_usage u INDEXED BY idx_llm_usage_node_usage
            JOIN plans p ON p.id=u.plan_id AND p.owner_kind='thread' AND p.owner_id=u.thread_id
            WHERE u.plan_node_id=n.value
            GROUP BY u.model,u.context_manifest_id
          )
        )) k
      ) g {identity_join("g")}
    ) GROUP BY node_id,{IDENTITY_GROUP}
"""


def _bound(params: dict[str, Any], task_ids: Collection[str] | None) -> dict[str, Any]:
    """The query binds, with the task ids a caller narrowed the read to."""
    bound = query_params(params)
    return bound if task_ids is None else {**bound, "task_ids": json.dumps(sorted(task_ids))}


# The accepted tasks and the nodes of their chains: ``task_id, period, settled_at, node_id``.
_ACCEPTED_ROWS = "SELECT o.id AS task_id,o.period,o.settled_at,c.node_id FROM outcome_rows o JOIN chain c ON c.task_id=o.id"
# The seeds' (``chain_ctes(seeded=True)``): no period, usage read to the seed's own terminal time.
_SEED_ROWS = "SELECT s.task_id,NULL,s.settled_at,c.node_id FROM seeds s JOIN seed_chain c ON c.task_id=s.task_id"
_CHAIN_ROWS = f"({_ACCEPTED_ROWS})"
_SEEDED_CHAIN_ROWS = f"({_ACCEPTED_ROWS} UNION ALL {_SEED_ROWS})"


# A chain node's stored groups (``core.node_usage_groups``) are its calls up to settlement exactly when the
# current definition has rebuilt every node and no group holds a call later than ``settled_at`` (``last_at`` is
# never below a group's latest call). Any other node is read from the ledger, as before.
_STORED_EXACT = (":groups_complete=1 AND NOT EXISTS ("
                 "SELECT 1 FROM llm_usage_node_groups l WHERE l.plan_node_id=x.node_id AND l.last_at>x.settled_at)")


def _cost_sql(chain_rows: str) -> str:
    """The grouped, classifiable usage of each task's chain calls up to its settlement, one chain row at a time."""
    return grouped_usage_per_row_sql(
        {"period": "x.period", "task_id": "x.task_id"},
        f"{chain_rows} x", "u.plan_node_id=x.node_id AND u.created_at<=x.settled_at",
        stored=("g.plan_node_id=x.node_id", _STORED_EXACT),
    )


def materialize_chain(db, params: dict[str, Any], task_ids: Collection[str] | None = None, *, seeded: bool = False,
                      nested_runs: bool = False) -> str:
    """Walk the chains of the prepared periods' accepted tasks (or only ``task_ids``) once into a temporary table
    the readers below can share. With ``seeded`` (needs ``task_ids``) the terminal ``task_ids`` that no accepted
    chain reaches and no revision replaced are walked too, each read to its own terminal time (``chain_ctes``);
    ``nested_runs`` also walks a nested run's tasks that only another plan's accepted step reaches.

    Returns the table to pass as ``chain_rows``; it belongs to the request connection and the next call replaces its
    rows, so the caller empties it when done.

    The table is created once per connection, before any write (see ``create_tables``), and refilled, never dropped:
    creating or dropping a table changes the connection's schema, which expires every statement it has prepared, so
    each would be planned again on its next run, whichever job sends it."""
    prefix, source, bound = _chain_source(params, task_ids, None, seeded, nested_runs)
    if seeded:
        run_nodes, run_keys = db.execute(RUN_NODES_SQL, {"task_ids": bound["task_ids"]}).fetchone()
        bound = {**bound, "run_nodes": run_nodes, "run_keys": run_keys}
    db.execute(CHAIN_DDL)
    db.execute(f"DELETE FROM {CHAIN_TABLE}")
    db.execute(f"INSERT INTO {CHAIN_TABLE} {prefix} SELECT task_id,period,settled_at,node_id FROM {source}", bound)
    return CHAIN_TABLE


def clear_chain(db) -> None:
    """Empty the table :func:`materialize_chain` filled; the pooled connection outlives the caller."""
    db.execute(f"DELETE FROM {CHAIN_TABLE}")


def _chain_source(params: dict[str, Any], task_ids: Collection[str] | None, chain_rows: str | None,
                  seeded: bool = False, nested_runs: bool = False) -> tuple[str, str, dict[str, Any]]:
    """The CTE prefix, the chain rows to select from and the binds: the walk itself, unless a table already holds it."""
    if chain_rows is not None:
        return "", chain_rows, {}
    prefix = (scope_cte() + outcome_ctes(query_params(params)["grain"], limited_to_range=False)
              + chain_ctes(only_tasks=task_ids is not None, seeded=seeded, nested_runs=nested_runs))
    return prefix, _SEEDED_CHAIN_ROWS if seeded else _CHAIN_ROWS, _bound(params, task_ids)


def query_model_costs(
    db, params: dict[str, Any], resolve: Callable[[Mapping[str, Any]], ModelIdentity],
    task_ids: Collection[str] | None = None, chain_rows: str | None = None,
) -> list[dict[str, Any]]:
    """Return each accepted task's classified usage per identity, for the periods the page grain prepared.

    ``task_ids`` narrows the read to those tasks' chains; their figures are unchanged. ``chain_rows`` is the table
    :func:`materialize_chain` filled for them (seeds included, if it was seeded: their rows carry no period and
    their own ``task_id``), so a caller that also reads the gaps walks the chains once."""
    prefix, source, bound = _chain_source(params, task_ids, chain_rows)
    bound = {**bound, "groups_complete": int(node_usage_groups.ready(db))}
    rows = []
    for row in (dict(item) for item in fetch_all(db, prefix + _cost_sql(source), bound)):
        identity = resolve(row)
        rows.append({**row, "model": identity.key, "identity": identity})
    return classify_usage_rows(rows, endpoint_listings(db))


def query_recording_gaps(db, params: dict[str, Any], task_ids: Collection[str] | None = None,
                         chain_rows: str | None = None) -> set[str]:
    """Accepted tasks in the prepared periods with a call that failed to record before acceptance."""
    prefix, source, bound = _chain_source(params, task_ids, chain_rows)
    sql = prefix + f"""
        SELECT DISTINCT x.task_id AS task_id FROM {source} x
        JOIN plan_node_events e ON e.node_id=x.node_id AND e.event='usage_recording_failed'
          AND e.created_at<=x.settled_at
    """
    return {str(row["task_id"]) for row in db.execute(sql, bound).fetchall()}
