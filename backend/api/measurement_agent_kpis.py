"""Read an agent's declared KPI values from Measurement's event store."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from api.measurement_partial import grain_instant
from api.measurement_scope import MeasurementScope, resolve_grain, validate_scope
from core.agent_kpi_eval import ActivityIndex, KpiRead
from core.agent_kpi_formula import cost_ids, prepare, unfit, unfit_answer
from core.agent_kpi_operands import Event, timestamp
from core.agent_kpi_read import (bounded_names, definitions, event_names, facts, history_events,
                                 lookback_names)
from core.correction_attribution import attributed_facts
from core.kpi_thread_cost import thread_costs
from core.measurement_scope import Grain
from core.workflow_builtin_operands import Value, prepare_builtin, read_builtin, scoped_runs
from infra.auth import require_user
from infra.database import get_db
from infra.db_async import run_bulk
from tools.workflow_task_fields import version_short_hash

router = APIRouter()


_SHORT_PERIOD_FIELDS = ("period", "value", "n", "unknown", "status", "reason", "partial")


def short_grain(grain: Grain) -> Grain:
    """``grain`` narrowed to the two periods the short form keeps: the last complete one and the current one."""
    return replace(grain, periods=grain.periods[-1:], starts=grain.starts[-2:])


def short_kpis(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The short form: each KPI of a read with only its current and last completed period."""
    def trim(period: dict[str, Any]) -> dict[str, Any]:
        return {key: period[key] for key in _SHORT_PERIOD_FIELDS if key in period}

    return [{"name": item["name"], "definition_version": item["definition_version"], "workflow": item["workflow"],
             "current": trim(item["periods"][-1]), "last_complete": trim(item["periods"][-2])}
            for item in result["kpis"]]


def settles_at(end: datetime, spec: dict[str, Any]) -> datetime:
    """When a period ending at ``end`` has settled: its KPI's settle days after the end."""
    return end + timedelta(days=spec.get("settle_days", 0))


def _repositories(db, project: str | None) -> set[str]:
    if project is None:
        return set()
    from events.connectors.github_notifications_feed import github_repositories_for_policy
    from infra.project_repo_policy import list_registered_repo_policies

    return {repo.lower() for policy in list_registered_repo_policies(db=db, project_id=project)
            for repo in github_repositories_for_policy(policy)}


def _versions(rows) -> list[dict[str, Any]]:
    first: dict[str, datetime] = {}
    for row in rows:
        version = row.version or ""
        if version not in first or row.ts < first[version]:
            first[version] = row.ts
    ordered = sorted((version for version in first if version not in ("", "legacy")), key=lambda version: first[version])
    labels: list[dict[str, Any]] = [{"version": version, "label": f"v{index}", "first_seen": first[version].isoformat(),
               "short_hash": version_short_hash(version)} for index, version in enumerate(ordered, 1)]
    if "legacy" in first:
        labels.insert(0, {"version": "legacy", "label": "Legacy (rebuilt)", "first_seen": first["legacy"].isoformat(), "short_hash": None})
    if "" in first:
        labels.append({"version": "", "label": "Unversioned", "first_seen": first[""].isoformat(), "short_hash": None})
    return labels


def _builtins(spec: dict[str, Any]) -> set[str]:
    needed = {op['builtin'] for op in (spec['num'], spec.get('den', {})) if 'builtin' in op}
    if spec.get('formula') == 'rate_per_run':
        needed.add('runs')
    return needed


def _problem(item: dict[str, Any]) -> str | None:
    """Why this KPI can't be computed, or None. One that counts a workflow's runs needs that workflow:
    without it only this KPI is not tracked, and the agent's other KPIs still read."""
    if (problem := unfit(item["spec"])) is not None:
        return problem
    if item["workflow"] is None and _builtins(item["spec"]):
        return ("the workflow whose runs it counts was moved, removed or is no longer yours. To keep it, sync it "
                "from the folder of a workflow you own. To drop it, do that once, then delete it")
    return None


def _builtin_value(result, version: str | None) -> Value:
    if result.reason:
        return Value(None, 0, reason=result.reason)
    values = list(result.versions.values()) if version is None else [
        result.versions.get(version or None, Value(0, 0))]
    known = [entry.value for entry in values if entry.value is not None]
    n = sum(entry.n for entry in values)
    unknown = sum(entry.unknown for entry in values)
    amount = sum(known) if known else None
    if n and n == unknown and all(entry.value is None or entry.n == 0 for entry in values):
        amount = None
    return Value(amount, n, unknown)


def _read(user_id: str, project: str, agent: str, grain) -> dict[str, Any]:
    db = get_db()
    try:
        scope = validate_scope(db, user_id, project, agent)
        if scope.agent is None:
            raise HTTPException(400, "agent is required")
        actual_project = db.execute("SELECT project_id FROM threads WHERE id=?", (agent,)).fetchone()[0]
        return _read_scoped(db, user_id, scope, actual_project, grain)
    finally:
        db.close()


def read_own(user_id: str, thread_id: str, grain) -> dict[str, Any]:
    """The calling thread's own KPIs, promoted agent or not; the caller's identity is the authorization."""
    db = get_db()
    try:
        row = db.execute("SELECT project_id FROM threads WHERE id=? AND user_id=?", (thread_id, user_id)).fetchone()
        if not row:
            raise HTTPException(404, "thread not found")
        # A thread outside any project reads at All work, as the agent route does; the agent narrows it.
        return _read_scoped(db, user_id, MeasurementScope(project=row[0] or "all", agent=thread_id), row[0], grain)
    finally:
        db.close()


def _workflow_builtin_reads(db, user_id, scope, workflow_names, windows):
    """Each workflow's builtin reads, once per period, however many KPIs use them (#3210).

    Returns the per-workflow, per-period builtin reads and the prepared workflows, which the
    version labels also read their nodes from.
    """
    if not workflow_names:
        return {}, {}
    ledger = attributed_facts(db) if any('corrections' in wanted for wanted in workflow_names.values()) else []
    scoped = scoped_runs(db, user_id, scope)
    prepared = {workflow: prepare_builtin(db, workflow, user_id, scope, wanted, ledger, scoped)
                for workflow, wanted in workflow_names.items()}
    reads = {workflow: [{name: read_builtin(db, builtin=name, workflow=workflow, user_id=user_id, scope=scope,
                                            start=start.isoformat(), end=end.isoformat(),
                                            prepared=prepared[workflow])
                         for name in wanted} for start, end in windows]
             for workflow, wanted in workflow_names.items()}
    return reads, prepared


def _by_name(events: list[Event]) -> Callable[[set[str]], list[Event]]:
    """Read the events of a set of names, in the order given, without looking at every event.

    ``facts`` returns them name by name, so a read passes over one run per name (#3210)."""
    runs = [(name, list(rows)) for name, rows in groupby(events, key=lambda event: event.name)]
    return lambda wanted: [event for name, rows in runs if name in wanted for event in rows]


def _read_scoped(db, user_id: str, scope: MeasurementScope, actual_project: str | None, grain) -> dict[str, Any]:
    agent = scope.agent
    declarations = definitions(db, agent)
    kpis = [item for item in declarations if item["kind"] == "kpi"]
    names = set().union(*(event_names(item["spec"]) for item in kpis))
    repositories = _repositories(db, actual_project)
    boundaries = [grain_instant(start) for start in grain.starts] + [grain_instant(grain.current_end)]
    # Only a built-in name that nothing declares and no formula reads before the earliest period
    # is fetched from that period on (#3210); each such name's oldest older row is restored for
    # the version labels' first sighting. Every other name is read whole.
    bounded = bounded_names(db, names, lookback_names(kpis))
    events = facts(db, agent, actual_project, declarations, names, repositories,
                   since=boundaries[0], bounded=bounded)
    events += history_events(db, agent, actual_project, names, repositories, bounded, boundaries[0])
    # The page's calendar is the viewer's zone, so a KPI that names its own day is placed by these local dates.
    zone = ZoneInfo(grain.zone)
    now = datetime.now(timezone.utc)
    workflow_names: dict[str, set[str]] = {}
    # A KPI the evaluator can't compute selects no operands and reads as not tracked, with its reason.
    problems = [_problem(item) for item in kpis]
    for item, problem in zip(kpis, problems):
        if problem is None and (needed := _builtins(item['spec'])):
            workflow_names.setdefault(item['workflow'], set()).update(needed)
    windows = list(zip(boundaries, boundaries[1:]))
    builtin_reads, prepared = _workflow_builtin_reads(db, user_id, scope, workflow_names, windows)
    named = _by_name(events)
    selections = [prepare(item["spec"], named(event_names(item["spec"]))) if problem is None else {}
                  for item, problem in zip(kpis, problems)]
    # Each fitted KPI's buckets are grouped once here; every period and version reads from
    # them, instead of re-scanning the facts per call as evaluate does (#3210).
    day_windows = [(start.astimezone(zone).date(), end.astimezone(zone).date())
                   for start, end in windows]
    activity = ActivityIndex(events)
    reads = [KpiRead(item["spec"], windows, day_windows, chosen, activity) if problem is None else None
             for item, problem, chosen in zip(kpis, problems, selections)]
    # A cost_of operand's threads are priced once for every KPI and period, and only those a
    # period in this read counts: the ledger is never read for the agent's older threads.
    costs = thread_costs(db, user_id, set().union(*(cost_ids(read.spec, {"num": read.counted_rows()})
                                                    for read in reads if read is not None)))
    results = []
    for item, problem, read in zip(kpis, problems, reads):
        spec = item["spec"]
        file_events = {entry["name"] for entry in declarations
                       if entry["kind"] == "event" and entry["file_path"] == item["file_path"]}
        builtin_names = _builtins(spec) if problem is None else set()
        version_rows = named(file_events | event_names(spec))
        if builtin_names:
            version_rows += [Event('', timestamp(row['created_at']), {}, None, row['workflow_version'], 'Observed')
                             for row in prepared[item['workflow']].nodes]
        versions = _versions(version_rows)
        periods = []
        for index, period in enumerate((*grain.periods, grain.current)):
            start, end = windows[index]
            days: tuple[date, date] = (start.astimezone(zone).date(), end.astimezone(zone).date())
            builtin_results = {name: builtin_reads[item['workflow']][index][name] for name in builtin_names}
            if read is not None:
                value = read.value(index, None, builtins={name: _builtin_value(result, None)
                                                          for name, result in builtin_results.items()},
                                   thread_costs=costs, days=days)
            else:
                value = unfit_answer(problem)
            value["partial"] |= now < settles_at(end, spec)
            by_version = []
            for version in versions:
                version_builtins = {name: _builtin_value(result, version['version'])
                                    for name, result in builtin_results.items()}
                if read is not None:
                    part = read.value(index, version["version"], builtins=version_builtins,
                                      thread_costs=costs, days=days)
                else:
                    part = unfit_answer(problem)
                part["partial"] |= now < settles_at(end, spec)
                by_version.append({"version": version["version"], **part})
            periods.append({"period": period, **value, "versions": by_version})
        results.append({"name": item["name"], "definition_version": item["version"], "spec": spec,
                        "workflow": item["workflow"], "versions": versions, "periods": periods})
    return {"scope": scope.response(), "kpis": results}


@router.get("/agent-kpis")
async def agent_kpis(project: str = Query(...), agent: str = Query(...),
                     timezone_name: str = Query(..., alias="timezone"), grain: str = "days",
                     summary: bool = False, user: dict = Depends(require_user)):
    """Return each synced KPI's per-period and per-version values.

    With ``summary``, return only each KPI's current and last completed period, for a reader that can't
    take the whole answer.
    """
    page_grain = resolve_grain(grain, timezone_name)
    if not summary:
        return await run_bulk(_read, user["id"], project, agent, page_grain)
    result = await run_bulk(_read, user["id"], project, agent, short_grain(page_grain))
    return {"scope": result["scope"], "kpis": short_kpis(result)}
