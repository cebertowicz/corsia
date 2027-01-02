"""The series index's cost metadata: the scope's whole-ledger known cost and unknown-cost share."""

from __future__ import annotations

from typing import Any

from api.measurement_scope import scope_cte
from api.usage_rollup import rollup_bound, usage_source

# Day bounds that hold every stored ledger instant, so the rollup's hours apply whole.
_ALL_HISTORY = ("0001-01-01", "9999-12-31")


def index_cost(db, params: dict[str, Any]) -> dict[str, float | int]:
    """Sum the scope's whole ledger from the hourly rollup where it covers and raw rows past it.

    This is how the Cost card reads usage; summing every raw row cost seconds on a large install.
    With nothing covered yet, the plain sum is the cheaper raw read of the same figures.
    """
    bound = rollup_bound(db, _ALL_HISTORY[0], _ALL_HISTORY[1])
    if bound:
        cost = db.execute(scope_cte() + f"""
            SELECT COALESCE(SUM(u.cost_usd),0) AS known_cost_usd, COALESCE(SUM(u.records),0) AS n,
              COALESCE(SUM(u.records),0)-COALESCE(SUM(u.cost_records),0) AS unknown_cost_rows
            FROM {usage_source('scope_threads')} u
        """, {**params, "from_ts": _ALL_HISTORY[0], "to_ts": _ALL_HISTORY[1], "rollup_through": bound}).fetchone()
    else:
        cost = db.execute(scope_cte() + """
            SELECT COALESCE(SUM(cost_usd),0) AS known_cost_usd, COUNT(*) AS n,
              COUNT(*)-COUNT(cost_usd) AS unknown_cost_rows
            FROM llm_usage WHERE thread_id IN (SELECT id FROM scope_threads)
        """, params).fetchone()
    total = int(cost["n"] or 0)
    return {"known_cost_usd": float(cost["known_cost_usd"] or 0),
            "unknown_cost_share": (int(cost["unknown_cost_rows"] or 0) / total if total else 0)}
