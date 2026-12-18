"""Read synced KPI declarations and their scoped outcome facts."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from collections.abc import Set as AbstractSet
from typing import Any, Mapping

from core.agent_kpi_operands import Event, timestamp
from core.measurement_scope import MeasurementScope, scope_cte
from infra.measure_registry import workflow_for_file
from infra.outcome_event_attributes import ATTRIBUTE_ALLOWLISTS
from tools.workflow_owners import thread_workflow_owners


def definitions(db: sqlite3.Connection, owner: str) -> list[dict[str, Any]]:
    """Return latest live definitions and file metadata for an agent."""
    rows = db.execute("""SELECT d.kind,d.name,d.version,d.spec_json,d.file_path,d.version_attr
        FROM measure_definitions d
        WHERE d.owner_thread_id=? AND d.version=(SELECT MAX(v.version) FROM measure_definitions v
          WHERE v.owner_thread_id=d.owner_thread_id AND v.kind=d.kind AND v.name=d.name)
          AND d.removed=0""", (owner,)).fetchall()
    workflows = thread_workflow_owners(owner, db)
    return [{"kind": row[0], "name": row[1], "version": row[2], "spec": json.loads(row[3]),
             "file_path": row[4], "version_attr": row[5],
             "workflow": workflow_for_file(row[4], owner, workflows)} for row in rows]


def event_names(spec: Mapping[str, Any]) -> set[str]:
    """Find each event needed by a KPI, including match and coverage operands."""
    result: set[str] = set()
    operands = [spec.get("num"), spec.get("den")]
    coverage = spec.get("coverage") or {}
    operands.extend([coverage.get("of"), coverage.get("labelled")])
    for operand in operands:
        if not isinstance(operand, dict):
            continue
        for entry in [operand, *operand.get("match", [])]:
            name = entry.get("event")
            if isinstance(name, str):
                result.add(name)
            elif isinstance(name, list):
                result.update(name)
    return result


def _label(row: sqlite3.Row, owner: str, workers: set[str]) -> str:
    if row["provenance"] in ("observed", "instrumented"):
        return "Observed"
    if row["provenance"] == "imported":
        return "Imported"
    if row["corroborated_by"]:
        return "Corroborated"
    emitter = row["agent_thread_id"]
    return "Self-reported" if emitter == owner or emitter in workers else "Reported by another agent"


def _operand_event_names(operand: Any) -> set[str]:
    """The event names one operand reads, including its match clauses' partners."""
    result: set[str] = set()
    if not isinstance(operand, Mapping):
        return result
    for entry in [operand, *operand.get("match", [])]:
        name = entry.get("event")
        if isinstance(name, str):
            result.add(name)
        elif isinstance(name, list):
            result.update(name)
    return result


def lookback_names(kpis: list[dict[str, Any]]) -> set[str]:
    """Event names whose reads must stay unbounded: older rows change what a result says.

    Three readings need rows before the first period: a ``level`` formula (a key seen before
    the period is unknown, not absent, and its day bucketing reads the declared day whatever
    the source time says), a ``latest``/``first`` operand (the pick is across all history),
    and a ``match`` clause (a partner anywhere counts for exists/absent/exactly_one, and
    ``anchor`` moves a row to its newest partner). A version label also reads all history:
    every name whose attribute allowlist (``ATTRIBUTE_ALLOWLISTS``) carries
    ``workflow_version`` is included, derived from the allowlist so a later intake that adds
    the attribute to another name is covered, because its versions could be older than the
    earliest period. Every other name — a plain count, ratio, share or percentile over
    windowed rows, on a name no allowlist gives a version — can bound its read to the
    earliest period without changing a result. Declared names are never bounded here: facts() fetches them whole,
    because their own declared version attribute can carry any value.
    """
    result = {name for name, attrs in ATTRIBUTE_ALLOWLISTS.items() if "workflow_version" in attrs}
    for item in kpis:
        spec = item["spec"]
        level = spec.get("formula") == "level"
        coverage = spec.get("coverage") or {}
        operands = [spec.get("num"), spec.get("den"), coverage.get("of"), coverage.get("labelled")]
        for operand in operands:
            if not isinstance(operand, Mapping):
                continue
            if level or "latest" in operand or "first" in operand:
                result |= _operand_event_names(operand)
            elif "match" in operand:
                result |= _operand_event_names(operand)
    return result


def _scope_ok(row: sqlite3.Row, attrs: dict[str, Any], definition: dict[str, Any] | None,
              workers: set[str], project: str | None, user_threads: set[str],
              repositories: set[str]) -> bool:
    """The one scope test facts() applies, shared with the history walk."""
    if definition is not None:
        return row["agent_thread_id"] in workers and row["project_id"] == project
    if row["event_name"].startswith("github."):
        return str(attrs.get("repo", "")).lower() in repositories
    return project is not None and row["project_id"] == project and row["agent_thread_id"] in user_threads


def _event(row: sqlite3.Row, owner: str, workers: set[str],
           declared: dict[str, Any], attrs: dict[str, Any]) -> Event:
    """One stored row as an Event, with the owner flag and version facts() reads onto it."""
    definition = declared.get(row["event_name"])
    attrs["_declared_by_owner"] = definition is not None and row["agent_thread_id"] in workers
    version = attrs.get("workflow_version")
    if not version and definition and definition["version_attr"]:
        version = attrs.get(definition["version_attr"])
    return Event(row["event_name"], timestamp(row["ts"]), attrs, row["subject_key"], version,
                 _label(row, owner, workers))


_SELECT = """SELECT event_name,ts,subject_key,project_id,agent_thread_id,attributes,provenance,corroborated_by
        FROM outcome_events WHERE event_name=?{} AND retracted_at IS NULL"""


def facts(db: sqlite3.Connection, owner: str, project: str | None, declarations: list[dict[str, Any]],
          names: set[str], repositories: set[str], since: datetime | None = None,
          unbounded: AbstractSet[str] = frozenset()) -> list[Event]:
    """Load owner/worker facts and platform facts in the project's repository scope.

    With ``since``, names outside ``unbounded`` read only rows from that instant on, one
    index range per name on (event_name, ts); the rest read all time as before, declared names
    included: a declared event's own version attribute is allowlisted by the file, so its
    versions can be older than the earliest period. Names are read in sorted order so the
    result keeps the order one unbounded query returned.
    """
    user_id = db.execute("SELECT user_id FROM threads WHERE id=?", (owner,)).fetchone()[0]
    params = MeasurementScope(project="all", agent=owner).params(user_id)
    workers = {r[0] for r in db.execute(scope_cte() + "SELECT id FROM scope_threads", params)}
    declared = {d["name"]: d for d in declarations if d["kind"] == "event"}
    user_threads = {r[0] for r in db.execute("SELECT id FROM threads WHERE user_id=?", (user_id,))}
    bound = since.astimezone(timezone.utc).isoformat() if since is not None else None
    rows: list[sqlite3.Row] = []
    for name in sorted(names | set(declared)):
        if bound is not None and name not in unbounded and name not in declared:
            rows.extend(db.execute(_SELECT.format(" AND ts>=?"), (name, bound)).fetchall())
        else:
            rows.extend(db.execute(_SELECT.format(""), (name,)).fetchall())
    result = []
    for row in rows:
        attrs = json.loads(row["attributes"])
        definition = declared.get(row["event_name"])
        if not _scope_ok(row, attrs, definition, workers, project, user_threads, repositories):
            continue
        result.append(_event(row, owner, workers, declared, attrs))
    return result


def history_events(db: sqlite3.Connection, owner: str, project: str | None,
                   declarations: list[dict[str, Any]], names: set[str], repositories: set[str],
                   unbounded: set[str]) -> list[Event]:
    """The oldest in-scope row of every name a bounded read does not fetch.

    A version label's ``first_seen`` — and the unversioned label itself — is read from the
    full history; a fetch bounded to the earliest period would otherwise drop the older
    labels' first sighting. This restores each bounded name's oldest sighting, applying the
    same scope test facts() applies. The writer allowlists keep every bounded name's version
    empty — every name whose allowlist carries ``workflow_version`` is kept unbounded by
    lookback_names(), derived from ``ATTRIBUTE_ALLOWLISTS`` — so the oldest row is the only
    history a bounded name can contribute. Declared names are never walked: facts() fetches them whole.
    """
    user_id = db.execute("SELECT user_id FROM threads WHERE id=?", (owner,)).fetchone()[0]
    params = MeasurementScope(project="all", agent=owner).params(user_id)
    workers = {r[0] for r in db.execute(scope_cte() + "SELECT id FROM scope_threads", params)}
    declared = {d["name"]: d for d in declarations if d["kind"] == "event"}
    user_threads = {r[0] for r in db.execute("SELECT id FROM threads WHERE user_id=?", (user_id,))}
    result = []
    for name in sorted(names | set(declared)):
        if name in unbounded or name in declared:
            continue
        definition = declared.get(name)
        if definition is not None:
            if not workers:
                continue
            clause = " AND project_id IS ? AND agent_thread_id IN ({})".format(",".join("?" * len(workers)))
            args = (name, project, *workers)
        elif name.startswith("github."):
            if not repositories:
                continue
            clause = " AND lower(json_extract(attributes,'$.repo')) IN ({})".format(
                ",".join("?" * len(repositories)))
            args = (name, *repositories)
        else:
            if project is None or not user_threads:
                continue
            clause = " AND project_id IS ? AND agent_thread_id IN ({})".format(",".join("?" * len(user_threads)))
            args = (name, project, *user_threads)
        row = db.execute(_SELECT.format(clause) + " ORDER BY ts LIMIT 1", args).fetchone()
        if row is not None:
            attrs = json.loads(row["attributes"])
            result.append(_event(row, owner, workers, declared, attrs))
    return result
