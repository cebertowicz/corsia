"""Measurement's reads of the corrections agents were asked to sort: the counts, and one list at a time."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, HTTPException, Query

from api.measurement_corrected_trend import correction_trend, period_list
from api.measurement_scope import resolve_grain, validate_scope
from core.correction_overview import Breakdown, correction_overview, group_list
from core.correction_points import correction_counts, correction_list
from core.correction_points_private import LocalOnly
from core.measurement_scope import MeasurementScope
from doceditor.document_scope import ProjectNotFound, scope_bases
from history.projection import in_read_snapshot
import infra.config as config
from infra.auth import require_human_user
from infra.database import get_db
from infra.db_async import run_bulk
from infra.packed_rows import fetch_all
from plans.public import newest_attachment_sql
from registry.path_access import path_allowed

# Sizes one reply, never what can be read: ``next_offset`` reaches every row. Each read finds every noted
# correction first, so a page of 200 takes about as long as one of 6 (37 and 32 ms over 5,000 corrections)
# and smaller pages would only add requests. Checking 200 different files outside the project adds about 0.1 s,
# and finding the files of 200 different lessons, at most, about 0.2 s.
PAGE_MAX = 200

# From each task's plan up to the plan of a chat that is no subagent. A subagent's plan hangs under the step the plan
# pane shows it under, finished or not: a correction often comes after its work was accepted. UNION drops a row it
# already has, which ends a malformed loop.
_SHOWN_IN_SQL = f"""
    WITH RECURSIVE climb(node_id,plan_id,step_id) AS (
      SELECT n.id,n.plan_id,NULL FROM plan_nodes n WHERE n.id IN (SELECT value FROM json_each(:nodes))
      UNION
      SELECT c.node_id,held.plan_id,held.id FROM climb c
        CROSS JOIN plans p ON p.id=c.plan_id AND p.owner_kind='thread'
        CROSS JOIN threads t ON t.id=p.owner_id AND t.spawned_by IS NOT NULL
        CROSS JOIN plan_nodes held ON held.id={newest_attachment_sql('p')} AND held.archived_at IS NULL
    )
    SELECT c.node_id,p.owner_id AS thread_id,c.step_id,held.title AS step_title FROM climb c
      CROSS JOIN plans p ON p.id=c.plan_id AND p.owner_kind='thread'
      CROSS JOIN threads t ON t.id=p.owner_id AND t.spawned_by IS NULL
      LEFT JOIN plan_nodes held ON held.id=c.step_id
"""


async def _scoped(read, project: str, agent: str, user: dict, *args: Any, **page: Any) -> dict[str, Any]:
    def query() -> dict[str, Any]:
        db = get_db()
        try:
            # One state of the database for the whole reply, so figures read apart still add up.
            return in_read_snapshot(
                db, lambda db: read(db, user["id"], validate_scope(db, user["id"], project, agent), *args, **page))
        finally:
            db.close()

    return await run_bulk(query)


def list_with_openings(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, read, *args: Any, limit: int, offset: int,
) -> dict[str, Any]:
    """One page of the rows ``read`` finds, and where each task and file it names opens.

    ``plan_target`` holds the chat whose plan shows the task, the row to go to (its step, when one is known) and,
    for work in a subagent's plan, the step that plan hangs under, with its title, because the chat's plan
    shows that step and not the task. It is null for a deleted task, for a subagent's plan no step holds, and when
    the task's chat or the chat it would open is Local only: neither is named.
    ``outside_project`` says the agent's chat may not show the file, by the rule the document viewer refuses it
    with. A subagent's chat is shown beside its parent's, under the parent's project.
    """
    private = LocalOnly(db)
    page = read(db, user_id, scope, *args, limit=limit, offset=offset, private=private)
    tasks = [task for item in page["items"] for task in item.get("about") or ()]
    rows = [_plan_row(task) for task in tasks]
    found = fetch_all(db, _SHOWN_IN_SQL, {"nodes": json.dumps(sorted({row for row in rows if row is not None}))})
    private.judge(row["thread_id"] for row in found)
    targets = {row["node_id"]: dict(row) for row in found if not private.thread(row["thread_id"])}
    for task, row in zip(tasks, rows, strict=True):
        task["plan_target"] = targets.get(row)
    _mark_files_outside(db, page["items"])
    return page


def _mark_files_outside(db: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
    written = [(item["agent_id"], item[name]) for item in items for name in ("instruction_file", "ending_file")
               if item.get(name) and item[name]["path"] is not None]
    projects = {row["id"]: row["project_id"] for row in fetch_all(
        db, "SELECT t.id,CASE WHEN p.id IS NULL THEN t.project_id ELSE p.project_id END AS project_id FROM threads t "
            "LEFT JOIN threads p ON p.id=t.spawned_by WHERE t.id IN (SELECT value FROM json_each(:ids))",
        {"ids": json.dumps(sorted({agent for agent, _file in written}))})}
    bases: dict[str | None, list[Path]] = {}
    for project in set(projects.values()):
        try:
            bases[project] = scope_bases(project, db)
        except ProjectNotFound:
            bases[project] = []
    outside: dict[tuple[str | None, str], bool] = {}
    for agent, file in written:
        asked = (projects[agent], file["path"])
        if asked not in outside:
            try:
                path = (config.WORKSPACE / file["path"]).resolve()
                outside[asked] = not path_allowed(path, bases[projects[agent]], db=db)
            except (OSError, RuntimeError):  # a link that loops leads nowhere known, and says so when pressed
                outside[asked] = False
        file["outside_project"] = outside[asked]


def _plan_row(task: dict[str, Any]) -> str | None:
    if task["title"] is None:
        return None
    return task["task_id"] if task["step_title"] is None else task["step_id"]


def register_corrected_mistakes_routes(router, *, require_user) -> None:
    """Attach these reads to the shared Measurement router without growing its module."""
    @router.get("/corrected-mistakes")
    async def corrected_mistakes(
        project: str = Query(...), agent: str = Query(...), user: dict = Depends(require_user),
    ):
        """Return how many corrections wait to be sorted and how many points were sorted or set aside."""
        return await _scoped(correction_counts, project, agent, user)

    # These carry agents' names and text they wrote, or are read by the screen alone: a machine credential is refused.
    @router.get("/corrected-mistakes/overview")
    async def corrected_mistakes_overview(
        project: str = Query(...), agent: str = Query(...),
        grain: str = Query(...), timezone: str = Query(...), user: dict = Depends(require_human_user),
    ):
        """Return the counts, and the sorted points by cause, by how they ended and by agent."""
        return await _scoped(correction_overview, project, agent, user, resolve_grain(grain, timezone))

    @router.get("/corrected-mistakes/trend")
    async def corrected_mistakes_trend(
        project: str = Query(...), agent: str = Query(...),
        grain: str = Query(...), timezone: str = Query(...), user: dict = Depends(require_human_user),
    ):
        """Return corrections and accepted outcomes in each completed period since the first correction."""
        return await _scoped(correction_trend, project, agent, user, resolve_grain(grain, timezone))

    @router.get("/corrected-mistakes/list")
    async def corrected_mistakes_list(
        name: Literal["waiting", "sorted", "set_aside"] | None = Query(None, alias="list"),
        breakdown: Breakdown | None = Query(None), group: str | None = Query(None), known: str = Query(""),
        period: date | None = Query(None), grain: Literal["days", "weeks"] | None = Query(None), timezone: str | None = Query(None),
        project: str = Query(...), agent: str = Query(...),
        limit: int = Query(PAGE_MAX, ge=1, le=PAGE_MAX), offset: int = Query(0, ge=0),
        user: dict = Depends(require_human_user),
    ):
        """Return one page of one list, one group of the sorted list or one period, newest first.

        ``next_offset`` is null on the last page.
        """
        read = _rows_asked(name, breakdown, group, known, period, grain, timezone)
        return await _scoped(list_with_openings, project, agent, user, *read, limit=limit, offset=offset)


def _rows_asked(name, breakdown, group, known, period, grain, timezone) -> tuple[Any, ...]:
    """The read that finds the rows, and what it is given."""
    if period is not None and grain and timezone and not (name or breakdown or group):
        resolve_grain(grain, timezone)
        return period_list, period, grain, timezone
    if period is None and name == "sorted" and breakdown and group:
        return group_list, breakdown, group, frozenset(known.split(","))
    if period is None and name and not (breakdown or group):
        return correction_list, name
    raise HTTPException(422, "Choose one list, one group of the sorted corrections, or one day or week.")
