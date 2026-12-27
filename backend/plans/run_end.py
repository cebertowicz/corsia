"""How a workflow run ends: required failure closes dependent work and the last close records the outcome.

A run is a phase built from a workflow definition; its steps are the phase's
children and never change the phase's own state (a parent reads as the roll-up
of its children). So the end of a run is a fact about its steps, written once
as a ``workflow_run_ended`` event on the phase.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

import plans.service as service
from infra.packed_rows import fetch_all
from plans import node_states

EVENT = "workflow_run_ended"
RUN_FAILED = "Closed because required task {title} {how}."
#: How the required step ended, by its state: it failed, or it was closed (the person's Won't do).
_HOW = {"failed": "failed"}
_NOT_DONE = "was not done"
#: Why the reply to a failed required step says the run is still open.
RUN_LEFT_OPEN = "The run stays open until these settle, since their workers still have open work: {titles}."
PROVENANCE = "plans.workflow_run"
_DONE = "done"
#: A step the run's failure closed before anyone started it.
_NOT_RUN = "not_run"
#: A started step the run's failure cut short: never filed under work not attempted, nor under an agent's skip.
_STOPPED = "stopped"


def _run_phase(db, node) -> bool:
    """Whether ``node`` is a phase whose children are workflow steps."""
    if node["kind"] != "phase" or node["workflow_ref"] is None:
        return False
    return db.execute(
        "SELECT 1 FROM plan_nodes WHERE plan_id=? AND parent_id=? AND workflow_step IS NOT NULL LIMIT 1",
        (node["plan_id"], node["id"]),
    ).fetchone() is not None


def _open_below(db, phase_id: str, where: str = "") -> list[str]:
    """Open nodes beneath ``phase_id``, deepest first, through the in-work walk.

    The walk keys on (plan_id, parent_id) so it rides the plan tree index: its cost is the
    run's own subtree, not the plan's settled history. ``where`` narrows the open rows.
    """
    return [str(row["id"]) for row in db.execute(
        "WITH RECURSIVE below(id,plan_id,depth) AS ("
        " SELECT n.id,n.plan_id,1 FROM plan_nodes p JOIN plan_nodes n"
        " ON n.plan_id=p.plan_id AND n.parent_id=p.id WHERE p.id=?"
        f" AND {node_states.in_work_sql('n')}"
        " UNION ALL SELECT n.id,n.plan_id,below.depth+1 FROM below JOIN plan_nodes n"
        " ON n.plan_id=below.plan_id AND n.parent_id=below.id"
        f" WHERE {node_states.in_work_sql('n')})"
        # CROSS JOIN keeps the walk's rows as the outer loop; a plain join let SQLite scan all of plan_nodes.
        " SELECT n.id FROM below CROSS JOIN plan_nodes n ON n.id=below.id"
        f" WHERE {node_states.open_sql('n')}{where}"
        " ORDER BY below.depth DESC,n.order_key", (phase_id,),
    )]


def open_nodes(db, phase_id: str) -> list[str]:
    """Open work beneath a run's phase, deepest first.

    The walk is the in-work walk of ``user_settle``. A task step remains open
    until it settles, even with children. A nested run's phase and other containers
    whose children are in work read as their leaves.
    """
    return _open_below(
        db, phase_id,
        " AND NOT (n.kind='phase' AND n.workflow_step IS NOT NULL)"
        f" AND NOT {node_states.is_container_sql('n')}",
    )


def close_run(
    node_id: str, reason: str, common: dict, *, expected_revision: int | None = None,
) -> tuple[service.PlanNode, list[str]]:
    """Close a node; a workflow run's phase takes the run's open work beneath it along, with the same reason.

    Closing the phase ends the whole run, required steps included, so an abandoned run never leaves
    steps no agent may close. That covers a whole run abandoned and an optional step that runs a nested
    workflow skipped; whether that step may be skipped is ``workflow_fields.refuse_required_skip``'s
    call, made before this. Deepest first, so each inner phase closes after its own steps. A close that
    is refused (a delegated worker still has open work) raises, and the caller's write rolls the whole
    close back. ``expected_revision`` is the node's, checked before anything closes. Returns the closed
    node and the ids closed beneath it, for release.
    """
    import plans.errors as errors
    from plans import closure, material_events

    db = common["db"]
    node = service._live_node_row(db, node_id)
    if expected_revision is not None:
        errors.require_node_revision(node, expected_revision)
    run = node["kind"] == "phase" and node["workflow_ref"] is not None
    below = _open_below(db, node_id) if run else []
    with material_events.telling_run_ends_last(db, actor_id=common["actor_id"], provenance=common["provenance"]):
        for open_id in below:
            closure.close_node(open_id, reason=reason, **common)
        return closure.close_node(node_id, reason=reason, **common), below


def _affected_ids(db, node, include_subwork: bool, failed_below: tuple[str, ...] = ()) -> set[str]:
    """Snapshot dependents of the step, or of a failed step inside it, anywhere in the run while edges exist."""
    rows = db.execute(
        "WITH RECURSIVE below(id) AS ("
        " SELECT id FROM plan_nodes WHERE parent_id=? AND plan_id=?"
        " UNION ALL SELECT n.id FROM below b CROSS JOIN plan_nodes n ON n.parent_id=b.id AND n.plan_id=?),"
        " downstream(id) AS ("
        " SELECT d.node_id FROM plan_node_dependencies d"
        " WHERE d.depends_on_node_id IN (SELECT value FROM json_each(?))"
        " UNION SELECT d.node_id FROM plan_node_dependencies d JOIN downstream x ON d.depends_on_node_id=x.id),"
        " affected(id) AS (SELECT downstream.id FROM downstream JOIN below b ON b.id=downstream.id UNION SELECT ? WHERE ?"
        " UNION SELECT n.id FROM affected a CROSS JOIN plan_nodes n ON n.parent_id=a.id AND n.plan_id=?)"
        " SELECT id FROM affected",
        (node["parent_id"], node["plan_id"], node["plan_id"], json.dumps([*failed_below, node["id"]]),
         node["id"], include_subwork, node["plan_id"]),
    )
    return {str(row["id"]) for row in rows}


def snapshot_dependents(db, node_id: str) -> dict[str, set[str]]:
    """Capture each affected run's dependents, per level, before any close removes dependency edges."""
    from plans.workflow_fields import creation_payload

    snapshots: dict[str, set[str]] = {}
    include_subwork = True
    failed_below: tuple[str, ...] = ()
    while True:
        node = service._node_row(db, node_id)
        if (node["workflow_step"] is None or node["parent_id"] is None
                or creation_payload(db, node_id).get("workflow_required") is not True
                or not _run_phase(db, service._node_row(db, node["parent_id"]))):
            return snapshots
        snapshots[node_id] = _affected_ids(db, node, include_subwork, failed_below)
        failed_below = (*failed_below, node_id)
        node_id, include_subwork = node["parent_id"], False


def fail_run(
    node_id: str, common: dict, how: str | None = None, *, snapshots: dict[str, set[str]] | None = None,
) -> tuple[list[str], list[str]]:
    """After a required step ends not done, close its dependent work with the reason.

    A run that is itself a required step of an outer run fails that run too, for the same ``how``.
    Its independent inner work remains open while the outer dependents close: those with an edge
    on the run's step, or on any failed step inside it, directly or through work the failure closes.
    Every level's dependents come from ``snapshots``, taken before the first close drops any edge;
    a caller that closed the step itself passes the snapshot it took before that close.
    Returns the ids closed and the ids whose close was refused. The closes carry
    this module's provenance, which is how the run's record tells a step never
    reached from one an agent chose to skip. Work whose close is refused (a
    delegated worker still has open work) stays open: the run ends when its
    owner settles it, and the reply says so (``RUN_LEFT_OPEN``). The caller
    releases and tells each closed node.
    """
    from plans import closure

    db = common["db"]
    if snapshots is None:
        snapshots = snapshot_dependents(db, node_id)
    if node_id not in snapshots:
        return [], []
    node = service._node_row(db, node_id)
    how = how or _HOW.get(node["state"], _NOT_DONE)
    reason = RUN_FAILED.format(title=node["title"], how=how)
    closed: list[str] = []
    refused: set[str] = set()
    affected = snapshots[node_id]
    progress = True
    while progress:
        progress = False
        for open_id in open_nodes(db, node["parent_id"]):
            if open_id not in affected or open_id in refused or service._node_row(db, open_id)["state"] in service._TERMINAL_STATES:
                continue
            try:
                closure.close_node(
                    open_id, reason=reason, actor_id=common["actor_id"],
                    provenance=PROVENANCE, db=db,
                )
            except service.PlanError:
                refused.add(open_id)
                continue
            closed.append(open_id)
            progress = True
    still_open = [open_id for open_id in refused if service._node_row(db, open_id)["state"] not in service._TERMINAL_STATES]
    outer_closed, outer_open = fail_run(node["parent_id"], common, how, snapshots=snapshots)
    return closed + outer_closed, still_open + outer_open


def record_if_ended(db, node_id: str, new_state: str) -> None:
    """After a node settles, record each run above it that has no open work left.

    A node accepted with a follow-up is not the end of its step: the follow-up is created next.
    """
    if new_state == "accepted_with_followup":
        return
    record_from(db, service._node_row(db, node_id)["parent_id"])


def record_from(db, parent_id: str | None) -> None:
    """Record each run at or above ``parent_id`` that has no open work left.

    A settle reaches it through ``record_if_ended``; a regroup calls it on the branch
    a node left, since moving the last open work out of a run ends that run too.
    """
    while parent_id is not None:
        parent = service._node_row(db, parent_id)
        if _run_phase(db, parent):
            if open_nodes(db, parent_id):
                return
            _record(db, parent)
        parent_id = parent["parent_id"]


def records(db, phase_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Each listed run phase's recorded end, by phase id; a phase that has not ended is absent.

    The one reader of ``workflow_run_ended`` (in SQL: ``node_waits.prerequisite_state_sql``): its first row is its record.
    ``_recorded_at`` is the event timestamp, not a field in the stored payload. A record written before a
    step field existed reads that field as its empty value, so every reader sees one shape: ``gate_mode`` and
    ``gate_answer`` arrived with #2055 and ``node_ids`` with #2064, and records from before then are still stored.
    """
    ids = list(dict.fromkeys(str(value) for value in phase_ids))
    if not ids:
        return {}
    found: dict[str, dict[str, Any]] = {}
    for row in fetch_all(
        db, "SELECT node_id,payload_json,created_at FROM plan_node_events WHERE event=?"
        " AND node_id IN (SELECT value FROM json_each(?)) ORDER BY created_at,rowid",
        (EVENT, json.dumps(ids)),
    ):
        if str(row["node_id"]) in found:
            continue
        record = json.loads(row["payload_json"])
        record["steps"] = [{"gate_mode": None, "gate_answer": None, "node_ids": [], **step}
                           for step in record["steps"]]
        found[str(row["node_id"])] = {**record, "_recorded_at": row["created_at"]}
    return found


def _ended(db, phase_id: str) -> dict[str, Any] | None:
    return records(db, [phase_id]).get(phase_id)


def _record(db, phase) -> None:
    """Write the one ``workflow_run_ended`` event of ``phase``; a second call writes nothing."""
    if _ended(db, phase["id"]) is not None:
        return
    steps, totals = _steps(db, phase)
    # Any path may close a required step (a run's failure, a retired worker, the person's Won't do):
    # a run completes only when every required step was done.
    failed = any(step["required"] and step["state"] != _DONE for step in steps)
    service._event(
        db, phase["id"], EVENT, actor_id=None, provenance=PROVENANCE,
        payload={
            "workflow_ref": phase["workflow_ref"], "workflow_version": phase["workflow_version"],
            "size": phase["size"], "outcome": "failed" if failed else "completed", "steps": steps, **totals,
        },
    )


def _steps(db, phase) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Each step of the run in definition order, and the run's own totals, both from the cost owner.

    Cost and time are the rolled figures of ``node_cost_scoped``: they include plans
    attached to a step (delegated work) and count wall-clock time once.
    """
    from plans import closure, gate_handoff_record, node_cost_scoped
    from plans.workflow_fields import creation_payload

    by_step: dict[str, list] = {}
    for row in db.execute(
        "SELECT * FROM plan_nodes WHERE plan_id=? AND parent_id=? AND workflow_step IS NOT NULL"
        " ORDER BY created_at,rowid",
        (phase["plan_id"], phase["id"]),
    ):
        by_step.setdefault(row["workflow_step"], []).append(row)
    wanted = [phase["id"], *(row["id"] for rows in by_step.values() for row in rows)]
    _own, rolled, _initiatives, _ledger = node_cost_scoped.project([], wanted, (), db=db)
    current = [rows[-1] for rows in by_step.values()]
    closed = [row for row in current if row["state"] == service.CLOSED]
    skipped = closure.settled_reasons(db, closed)
    by_failure = _closed_by_failure(db, [row["id"] for row in closed])
    listed = []
    for step, rows in by_step.items():
        last = rows[-1]
        created = creation_payload(db, rows[0]["id"])
        inner = _ended(db, last["id"]) if last["kind"] == "phase" else None
        if inner is not None and last["state"] == service.CLOSED and last["id"] not in by_failure \
                and skipped.get(last["id"]):
            # An agent or the person closed the nested step itself with a reason (``close_run``):
            # the step was skipped, whatever its abandoned inner run recorded.
            state = service.CLOSED
        elif inner is not None:
            if all(item["state"] == _NOT_RUN for item in inner["steps"]):
                state = _NOT_RUN
            else:
                state = _DONE if inner["outcome"] == "completed" else "failed"
        else:
            state = _DONE if last["state"] in service._ACCEPTED_STATES else last["state"]
            if last["id"] in by_failure:
                state = by_failure[last["id"]]
            elif last["archived_at"] is not None and last["state"] not in service._TERMINAL_STATES:
                state = service.CLOSED  # archiving an open optional step skips it
        # A step's rounds never overlap (a send-back or follow-up settles a round before the
        # next row opens), so their sum is their union.
        figures = [rolled[row["id"]] for row in rows]
        listed.append({
            "step": step, "state": state, "required": created.get("workflow_required") is True,
            "by": created.get("workflow_by", "agent"), "rounds": len(rows) - 1,
            "node_ids": [str(row["id"]) for row in rows],
            "skip_reason": skipped.get(last["id"]) if state in (service.CLOSED, _STOPPED) else None,
            "execution_seconds": sum(item["execution"]["seconds"] for item in figures),
            "waiting_seconds": sum(item["waiting"]["seconds"] for item in figures),
            "model_cost_usd": _sum(item["model_cost_usd"]["known"] for item in figures),
            "cost_unknown_rows": sum(item["model_cost_usd"]["unknown_rows"] for item in figures),
            "inner_workflow_ref": last["workflow_ref"] if inner is not None else None,
            "inner_workflow_version": last["workflow_version"] if inner is not None else None,
            "gate_mode": created.get("workflow_gate_mode"),
            "gate_answer": gate_handoff_record.first_answer(db, [row["id"] for row in rows])[0]
            if created.get("workflow_gate") == "acceptance" else None,
        })
    own = rolled[phase["id"]]
    totals = {
        "execution_seconds": own["execution"]["seconds"], "waiting_seconds": own["waiting"]["seconds"],
        "model_cost_usd": own["model_cost_usd"]["known"], "cost_unknown_rows": own["model_cost_usd"]["unknown_rows"],
    }
    return listed, totals


def _closed_by_failure(db, node_ids: list[str]) -> dict[str, str]:
    """Of ``node_ids``, the ones a failed required step closed (``fail_run``): not run if never started, else stopped."""
    if not node_ids:
        return {}
    marks = ",".join("?" * len(node_ids))
    return {str(row["node_id"]): _NOT_RUN if row["prior_state"] == "pending" else _STOPPED for row in db.execute(
        "SELECT node_id,prior_state FROM plan_node_events WHERE event='state_transition' AND new_state=?"
        f" AND provenance=? AND node_id IN ({marks})",
        (service.CLOSED, PROVENANCE, *node_ids),
    )}


def _sum(values) -> float | None:
    from plans.node_cost import sum_known

    return sum_known(values)


def summary(db, node_id: str) -> str | None:
    """One line on the run the call that settled ``node_id`` just ended, if it ended one.

    A run counts as just ended when its record was written after the node's own
    last transition; of nested runs ending together, the outermost speaks.
    """
    node = service._node_row(db, node_id)
    if node["state"] not in service._TERMINAL_STATES:
        return None
    since = None
    line = None
    parent_id = node["parent_id"]
    while parent_id is not None:
        parent = service._node_row(db, parent_id)
        if parent["kind"] == "phase" and parent["workflow_ref"] is not None:
            if since is None:
                since = db.execute(
                    "SELECT MAX(rowid) AS mark FROM plan_node_events WHERE node_id=? AND event='state_transition'",
                    (node_id,),
                ).fetchone()["mark"] or 0
            row = db.execute(
                "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=? AND rowid>? LIMIT 1",
                (parent_id, EVENT, since),
            ).fetchone()
            if row is not None:
                line = _line(json.loads(row["payload_json"]))
        parent_id = parent["parent_id"]
    return line


def _line(record: dict[str, Any]) -> str:
    steps = record["steps"]
    count = lambda state: sum(1 for step in steps if step["state"] == state)  # noqa: E731
    cost = record["model_cost_usd"]
    seconds = record["execution_seconds"]
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    elapsed = f"{hours}h {minutes}m" if hours else f"{minutes}m {secs}s" if minutes else f"{secs}s"
    stopped = f"{count(_STOPPED)} stopped, " if count(_STOPPED) else ""
    return (
        f"Run {record['workflow_ref']} {record['outcome']}: {count(_DONE)} done, "
        f"{count(service.CLOSED)} skipped, {stopped}{count(_NOT_RUN)} not run, {count('failed')} failed, {elapsed}, "
        + ("cost unknown" if cost is None or record["cost_unknown_rows"] else f"${cost:.2f}") + "."
    )
