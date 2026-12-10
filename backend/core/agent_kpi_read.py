"""Read synced KPI declarations and their scoped outcome facts."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from core.agent_kpi_operands import RETRACTED, Event, timestamp
from core.measurement_scope import MeasurementScope, scope_cte
from infra.measure_admission import parse_dedupe_key
from infra.measure_registry import REGISTRY, workflow_for_file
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


def _operand_mappings(spec: Mapping[str, Any]) -> list[Any]:
    """Each operand the KPI reads, in the order the evaluator names them."""
    operands: list[Any] = [spec.get("num"), spec.get("den")]
    coverage = spec.get("coverage") or {}
    operands.extend([coverage.get("of"), coverage.get("labelled")])
    return operands


def event_names(spec: Mapping[str, Any]) -> set[str]:
    """Find each event needed by a KPI, including match and coverage operands."""
    result: set[str] = set()
    for operand in _operand_mappings(spec):
        if not isinstance(operand, dict):
            continue
        for entry in [operand, *operand.get("match", [])]:
            name = entry.get("event")
            if isinstance(name, str):
                result.add(name)
            elif isinstance(name, list):
                result.update(name)
    return result


def ordered_latest_events(spec: Mapping[str, Any]) -> set[str]:
    """The events a KPI reads with ``latest`` and ``order``: the only ones whose retracted rows matter."""
    result: set[str] = set()
    for operand in _operand_mappings(spec):
        if isinstance(operand, dict) and "latest" in operand and "order" in operand:
            result.update(name for name in _event_names_of(operand))
    return result


def _event_names_of(operand: Mapping[str, Any]) -> list[str]:
    name = operand.get("event")
    return [name] if isinstance(name, str) else [entry for entry in name if isinstance(entry, str)] if isinstance(name, list) else []


def _label(row: sqlite3.Row, owner: str, workers: set[str]) -> str:
    if row["provenance"] in ("observed", "instrumented"):
        return "Observed"
    if row["provenance"] == "imported":
        return "Imported"
    if row["corroborated_by"]:
        return "Corroborated"
    emitter = row["agent_thread_id"]
    return "Self-reported" if emitter == owner or emitter in workers else "Reported by another agent"


def facts(db: sqlite3.Connection, owner: str, project: str | None, declarations: list[dict[str, Any]],
          names: set[str], repositories: set[str]) -> list[Event]:
    """Load owner/worker facts and platform facts in the project's repository scope."""
    return _in_scope(db, owner, project, declarations, names, repositories, retracted=False)


def tombstones(db: sqlite3.Connection, owner: str, project: str | None, declarations: list[dict[str, Any]],
               names: set[str], repositories: set[str]) -> list[Event]:
    """The retracted rows of ``names``, scoped exactly as :func:`facts` scopes a live read.

    A canonically retracted row keeps its ``dedupe_key`` and loses its attributes, so its dedupe attributes
    are recovered from the key by the one parser that owns that format, and the row carries the store's own
    retraction marker. Callers pass these to ``prepare()`` apart from ``facts()``: only an operand that
    picks with ``latest`` and ``order`` may see them.
    """
    return _in_scope(db, owner, project, declarations, names, repositories, retracted=True)


def _in_scope(db: sqlite3.Connection, owner: str, project: str | None, declarations: list[dict[str, Any]],
              names: set[str], repositories: set[str], *, retracted: bool) -> list[Event]:
    """One scoped read of ``outcome_events``, live rows or retracted ones."""
    user_id = db.execute("SELECT user_id FROM threads WHERE id=?", (owner,)).fetchone()[0]
    params = MeasurementScope(project="all", agent=owner).params(user_id)
    workers = {r[0] for r in db.execute(scope_cte() + "SELECT id FROM scope_threads", params)}
    declared = {d["name"]: d for d in declarations if d["kind"] == "event"}
    user_threads = {r[0] for r in db.execute("SELECT id FROM threads WHERE user_id=?", (user_id,))}
    stated = "IS NOT NULL" if retracted else "IS NULL"
    rows = db.execute(f"""SELECT event_name,ts,subject_key,project_id,agent_thread_id,attributes,provenance,
        corroborated_by,dedupe_key
        FROM outcome_events WHERE event_name IN (SELECT value FROM json_each(?)) AND retracted_at {stated}""",
        (json.dumps(sorted(names | set(declared))),)).fetchall()
    entries = REGISTRY.ensure_loaded(db).events if retracted else {}
    result = []
    for row in rows:
        attrs = json.loads(row["attributes"])
        definition = declared.get(row["event_name"])
        if definition is not None:
            if row["agent_thread_id"] not in workers or row["project_id"] != project:
                continue
        elif row["event_name"].startswith("github."):
            if str(attrs.get("repo", "")).lower() not in repositories:
                continue
        elif project is None or row["project_id"] != project or row["agent_thread_id"] not in user_threads:
            continue
        if retracted:
            entry = entries.get(row["event_name"])
            if entry is None:
                continue  # only a declared event has a dedupe key to read back
            attrs = {**parse_dedupe_key(row["dedupe_key"], entry), RETRACTED: True}
        attrs["_declared_by_owner"] = definition is not None and row["agent_thread_id"] in workers
        version = attrs.get("workflow_version")
        if not version and definition and definition["version_attr"]:
            version = attrs.get(definition["version_attr"])
        result.append(Event(row["event_name"], timestamp(row["ts"]), attrs, row["subject_key"], version,
                            _label(row, owner, workers)))
    return result
