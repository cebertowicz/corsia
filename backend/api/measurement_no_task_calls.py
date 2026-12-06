"""Work-tool calls made with no plan task selected, beside those made with one, for an agent to read.

Read-only over two tables Plans already writes at its tool boundary (``plans.tool_dispatches``):

| Count | Source |
|---|---|
| calls with no task | ``plan_unattributed_dispatches``: one row per Turn, its ``call_count`` of calls ``record`` returned False for |
| calls with a task | ``plan_tool_dispatches``: one row per call recorded under the caller's selected attempt |

Both come from the same branch in ``record`` for the same calls: a registry tool call by a live Turn, Plans'
own tools excluded. A call is counted under the thread that made it (the attempt's ``executor_thread_id`` for a
recorded call), and rolled into the scope's top-level agent the way ``/agents`` rolls a worker into its parent
(``scope_cte``'s ``root_id``).

What the read cannot show, stated on every response (``LIMITS``): the no-task count is a lower bound, because
the writer keeps it in memory until the Turn ends, so a restart mid-Turn or a failed write loses that Turn's
calls; and it exists only from the table's first row. Calls with a task are counted from that same instant, so
the share compares like with like; days before it are not listed.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from api.measurement_scope import validate_scope
from api.measurement_workflow_threads import labels as _labels
from core.measurement_scope import ScopeError, parse_zone, scope_cte
from infra.auth import require_user
from infra.database import get_db
from infra.db_async import run_bulk
from infra.packed_rows import fetch_all

router = APIRouter()

#: Days and agents per page when the reader names no ``limit``: a day is about 80 bytes and an agent about 200,
#: so 50 of each is about 14 KB, inside an agent tool's 32 KB.
PAGE = 50

#: What the counts cannot show, returned with every page.
LIMITS = (
    "calls_without_task is a lower bound: each Turn's count is kept in memory and written when the Turn ends, "
    "so a restart during a Turn, or a failed write, loses that Turn's calls.",
    "Nothing was counted before counting_started; calls with a task are counted from the same instant, "
    "and days before it are not listed.",
    "Counted: tool calls through CORSIA's tool registry by a running Turn. Plans' own tools are in neither count.",
)

_NO_TASK_SQL = """
    SELECT st.root_id AS root, replace(substr(u.created_at,1,:precision),'T',' ') AS bucket,
           SUM(u.call_count) AS calls
    FROM plan_unattributed_dispatches u JOIN scope_threads st ON st.id=u.thread_id
    WHERE u.created_at>=:from_ts AND u.created_at<:to_ts
    GROUP BY root, bucket
"""

_WITH_TASK_SQL = """
    SELECT st.root_id AS root, replace(substr(d.started_at,1,:precision),'T',' ') AS bucket, COUNT(*) AS calls
    FROM plan_tool_dispatches d JOIN plan_node_attempts a ON a.id=d.attempt_id
    JOIN scope_threads st ON st.id=a.executor_thread_id
    WHERE d.started_at>=:from_ts AND d.started_at<:to_ts
    GROUP BY root, bucket
"""


@router.get("/no-task-calls")
async def measurement_no_task_calls(
    project: str = Query(...),
    agent: str = Query(...),
    timezone_name: str = Query(..., alias="timezone"),
    from_day: date | None = Query(None, alias="from"),
    to_day: date | None = Query(None, alias="to"),
    offset: int = Query(0, ge=0),
    limit: int | None = Query(None, ge=1),
    user: dict = Depends(require_user),
) -> dict[str, Any]:
    """Return work-tool calls made with no plan task selected, with a task, and the no-task share.

    For the scope (``project``, ``agent`` as on the page; ``agent=none`` for the whole project) and the
    local dates ``from`` to ``to`` inclusive in ``timezone`` (default: the day counting started through today):
    ``total`` for the scope, ``agents`` (each top-level agent with its workers, most no-task calls first) and
    ``days`` (oldest first), each paged: up to ``limit`` of each from ``offset``, ``next_offset`` for the next
    page (null on the last), ``total`` on every page. ``limits`` says what the counts cannot show.
    """
    try:
        zone = parse_zone(timezone_name)
    except ScopeError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    if from_day and to_day and from_day > to_day:
        raise HTTPException(400, "from must not be after to")

    def query() -> dict[str, Any]:
        db = get_db()
        try:
            scope = validate_scope(db, user["id"], project, agent)
            return {"definition_version": 1, "scope": scope.response(), "timezone": timezone_name,
                    **no_task_calls(db, scope.params(user["id"]), zone, from_day, to_day,
                                    offset=offset, limit=limit or PAGE)}
        finally:
            db.close()

    return await run_bulk(query)


def no_task_calls(db: sqlite3.Connection, params: dict[str, Any], zone, from_day: date | None,
                  to_day: date | None, *, offset: int = 0, limit: int = PAGE,
                  now: datetime | None = None) -> dict[str, Any]:
    """The counts for one validated scope (``MeasurementScope.params``) and one local date range."""
    started = db.execute("SELECT MIN(created_at) AS first FROM plan_unattributed_dispatches").fetchone()["first"]
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    last = to_day or today
    body: dict[str, Any] = {"counting_started": started, "limits": list(LIMITS)}
    if started is None:
        return {**body, "window": None, "total": _figures(0, 0), "agents": [], "days": [],
                "offset": offset, "limit": limit, "next_offset": None}
    started_at = datetime.fromisoformat(started.replace("Z", "+00:00"))
    first = max(from_day or date.min, started_at.astimezone(zone).date())
    if first > last:
        return {**body, "window": None, "total": _figures(0, 0), "agents": [], "days": [],
                "offset": offset, "limit": limit, "next_offset": None}
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    midnights = [datetime.combine(day, time.min, zone).astimezone(timezone.utc) for day in (*days, last + timedelta(days=1))]
    precision = 13 if all(instant.minute == 0 for instant in midnights) else 16
    # Stored as ``isoformat`` text, so a whole-second bound with no offset sorts at or before every instant in
    # that second; the first row's own text is the bound when counting started after the first midnight.
    bounds = {**params, "precision": precision,
              "from_ts": started if started_at > midnights[0] else midnights[0].strftime("%Y-%m-%dT%H:%M:%S"),
              "to_ts": midnights[-1].strftime("%Y-%m-%dT%H:%M:%S")}
    no_task = _counts(db, _NO_TASK_SQL, bounds, zone, precision)
    with_task = _counts(db, _WITH_TASK_SQL, bounds, zone, precision)

    by_day: dict[str, list[int]] = {day.isoformat(): [0, 0] for day in days}
    by_agent: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for side, counts in enumerate((no_task, with_task)):
        for (root, day), calls in counts.items():
            if day in by_day:
                by_day[day][side] += calls
                by_agent[root][side] += calls
    names = _labels(db, by_agent)
    agents = sorted(({"id": root, "label": names.get(root), **_figures(*pair)} for root, pair in by_agent.items()),
                    key=lambda row: (-row["calls_without_task"], row["id"]))
    day_rows = [{"day": day, **_figures(*pair)} for day, pair in by_day.items()]
    end = offset + limit
    return {**body, "window": {"from": first.isoformat(), "to": last.isoformat()},
            "total": _figures(sum(pair[0] for pair in by_day.values()), sum(pair[1] for pair in by_day.values())),
            "agents": agents[offset:end], "days": day_rows[offset:end], "offset": offset, "limit": limit,
            "next_offset": end if end < max(len(agents), len(day_rows)) else None}


def _counts(db: sqlite3.Connection, sql: str, bounds: dict[str, Any], zone, precision: int) -> dict[tuple[str, str], int]:
    """Calls per (top-level agent, local day): grouped by UTC hour (or minute) in SQL, then placed in the zone."""
    found: dict[tuple[str, str], int] = defaultdict(int)
    form = "%Y-%m-%d %H" if precision == 13 else "%Y-%m-%d %H:%M"
    for row in fetch_all(db, scope_cte() + sql, bounds):
        instant = datetime.strptime(row["bucket"], form).replace(tzinfo=timezone.utc)
        found[(str(row["root"]), instant.astimezone(zone).date().isoformat())] += int(row["calls"])
    return found


def _figures(without_task: int, with_task: int) -> dict[str, Any]:
    """One row's counts and its no-task share of all counted calls (null when there were none)."""
    counted = without_task + with_task
    return {"calls_without_task": without_task, "calls_with_task": with_task,
            "share_without_task": round(without_task / counted, 4) if counted else None}
