"""Canonical acceptance-verifier rules for structured plan nodes."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

import plans.service as service
from plans import node_states, node_waits, open_descendants

_ACCEPTED_SQL = ",".join(f"'{state}'" for state in sorted(service._ACCEPTED_STATES))
_UNSETTLED_REFUSED = (
    "acceptance requires all child work to be settled: mark done or close what is "
    "open, archive what failed"
)
_RUN_COMPLETED = "The run completed: every required step was done."


def _require_current_evidence(connection, node) -> None:
    from plans import review_evidence

    evidence = review_evidence.latest(
        node["id"],
        requirements_revision=node["requirements_revision"],
        db=connection,
    )
    if evidence is None:
        raise service.PlanError(
            "acceptance requires review evidence for the current requirements:"
            " pass evidence (what you checked) with the accept"
        )
    for artifact_id in evidence["artifact_ids"]:
        link = connection.execute(
            """SELECT 1 FROM plan_node_artifact_links l
               JOIN artifact_identities a ON a.id=l.artifact_id
               WHERE l.node_id=? AND l.artifact_id=? AND l.role='result'
                 AND a.state='active'""",
            (node["id"], artifact_id),
        ).fetchone()
        if link is None:
            raise service.PlanError(
                "acceptance review evidence references an unavailable result artifact"
            )


def _require_children_settled(connection, node) -> list[str]:
    """Refuse a verdict over unsettled child work; return the completed runs it settles.

    Nothing beneath the node may be open or failed, as the node's stored counts
    say (``plans.open_descendants``), so a verdict over settled history reads
    no more than the plan's unsettled rows. The walk stops at a node out of the
    work, so a closed child's whole subtree -- a failed task under it included --
    is out, as ``work_ids`` rules for the rest of the plan. Only a refusal walks,
    to name everything in the way at once.

    A workflow run that completed is not in the way (#3329): its phase keeps its
    stored state when the run ends, and its recorded end says it is done. Nothing
    is written here, so a refusal is always about the whole of what is beneath.
    """
    from plans import archival, run_end

    runs: list[str] = []
    unnamed: list[str] = []
    counts = open_descendants.counted(connection, node["id"])
    if counts is not None:
        open_below, failed_below = counts
        unsettled = open_descendants.named(connection, node["id"], None, open_below=bool(open_below))
        ended = {run_id: end["outcome"] for run_id, end in run_end.records(connection, unsettled).items()}
        runs = _acceptable_runs(connection, ended)
        if not failed_below and len(runs) == len(unsettled):
            return runs
        unnamed = [*runs, *_failed_with_their_run(connection, ended, set(unsettled).difference(runs))]
    blocking = _walk_unsettled(connection, node, unnamed=unnamed)
    if blocking:
        raise service.PlanError(archival._naming(_UNSETTLED_REFUSED, blocking))
    return runs


def _acceptable_runs(connection, ended: dict[str, str]) -> list[str]:
    """The ended runs that completed and that nothing of their own holds back.

    What can hold one back is an unmet prerequisite, or its worker
    (``_held_by_worker``). Each would refuse the run's own acceptance, so it is
    read here, before anything is accepted.
    """
    completed = [run_id for run_id, outcome in ended.items() if outcome == "completed"]
    waiting = node_waits.unmet_prerequisites(connection, completed, compact=True, inherit=False)
    return [
        run_id for run_id in completed
        if not waiting.get(run_id) and not _held_by_worker(connection, service._node_row(connection, run_id))
    ]


def _failed_with_their_run(connection, ended: dict[str, str], in_the_way: set[str]) -> list[str]:
    """The failed runs that only the run around them can settle.

    A required step can't be closed on its own (``workflow_fields.refuse_required_skip``),
    so naming it sends the agent to a second refusal. Closing the run it belongs to
    settles both. That run must itself be ``in_the_way``, so something is always named.
    """
    from plans.workflow_fields import creation_payload

    return [
        run_id for run_id, outcome in ended.items()
        if outcome == "failed"
        and service._node_row(connection, run_id)["parent_id"] in in_the_way
        and creation_payload(connection, run_id).get("workflow_required") is True
    ]


def _accept_runs(
    connection, run_ids: list[str], *, actor_id: str | None, provenance: str, verified_by: str,
) -> None:
    """Accept the completed runs beneath a node as part of the node's own verdict (#3329).

    This leaves what marking each done by hand leaves: finished work holds nothing
    unsettled, so it still takes no new child.
    """
    from plans import archival, review_evidence

    for run_id in run_ids:
        # Read again each time: accepting an outer run accepts the runs nested in it.
        state = service._node_row(connection, run_id)["state"]
        if state in service._TERMINAL_STATES:
            continue
        archival.settle_watches(connection, run_id)
        if state == "pending":
            service._transition(
                connection, run_id, "active", actor_id=actor_id, provenance=provenance,
                verification_result=None, verified_by=None,
            )
        review_evidence.submit(
            run_id, evidence=_RUN_COMPLETED, expected_revision=None,
            actor_id=actor_id, provenance=provenance, db=connection,
        )
        service._transition(
            connection, run_id, "accepted", actor_id=actor_id, provenance=provenance,
            verification_result="passed", verified_by=verified_by,
        )


def _walk_unsettled(connection, node, *, unnamed: Iterable[str] = ()) -> list[str]:
    """The descendants in the work that are not accepted, deepest first, by walking the subtree.

    ``unnamed`` rows are walked through but left out of the answer.
    """
    from plans import archival

    return [str(row["id"]) for row in connection.execute(
        f"""WITH RECURSIVE descendants(id,depth) AS (
               SELECT n.id,1 FROM plan_nodes n
               WHERE n.parent_id=? AND {node_states.in_work_sql('n')}
               UNION ALL
               SELECT n.id,d.depth+1
               FROM plan_nodes n JOIN descendants d ON n.parent_id=d.id
               WHERE {node_states.in_work_sql('n')}
           )
           SELECT n.id FROM descendants d CROSS JOIN plan_nodes n ON n.id=d.id
           WHERE n.state NOT IN ({_ACCEPTED_SQL})
             AND n.id NOT IN (SELECT value FROM json_each(?))
           ORDER BY d.depth DESC,n.order_key,n.created_at
           LIMIT ?""",
        (node["id"], json.dumps(list(unnamed)), archival._NAMED_BLOCKERS + 1),
    )]


def _settle_delegated_work(
    connection, node, *, actor_id: str | None, provenance: str, verified_by: str,
) -> None:
    """Accept the steps the worker returned as part of this verdict; refuse the rest.

    The parent's acceptance of its delegated step is its verdict on what the
    worker returned -- the steps awaiting that verdict are accepted here, in
    the same write and with the same verification, and the worker is asked for
    nothing. Work the worker has not returned holds the verdict back only while
    the worker is still working on it; a worker that is idle or unreachable
    cannot settle it, so the verdict stands it down and those steps close
    (#1866). A run the returned steps end as failed, and those closes settle,
    tells what waits on it only that it closed (#5430).
    """
    child_plan_id = _worker_plan_id(connection, node)
    if child_plan_id is None:
        return
    from plans import delegation_harvest, material_events, projections, worker_retirement

    need = _worker_need(connection, child_plan_id)
    if need is not None:
        raise service.PlanError(
            f"acceptance waits for the worker's input: it blocked on you: {need}. "
            f"Answer with delegate_send(thread_id={node['spawned_thread_id']}, "
            f"plan_node_id={node['id']}), or close this step to stop the worker"
        )
    with material_events.telling_run_ends_last(connection, actor_id=actor_id, provenance=provenance):
        for leaf in delegation_harvest.returned_steps(connection, node):
            service._transition(
                connection, leaf["id"], "accepted", actor_id=actor_id,
                provenance=provenance, verification_result="passed",
                verified_by=verified_by,
            )
        if not projections.open_delegated_work(connection, child_plan_id):
            return
        if _worker_is_working(connection, node):
            raise service.PlanError(
                "acceptance requires all delegated child work to be settled: its "
                "worker is still working on it. Wait for its return, or close this "
                "step to stop the worker"
            )

        worker_retirement.close_open_steps(
            connection, child_plan_id, actor_id, reason=worker_retirement.STOOD_DOWN,
        )


def _held_by_worker(connection, node) -> bool:
    """Whether the node's worker may hold its acceptance back, read without writing.

    True wherever ``_settle_delegated_work`` would refuse. It is also true when a
    working worker's only open steps are ones it returned: that verdict is asked
    for on the node itself.
    """
    from plans import projections

    child_plan_id = _worker_plan_id(connection, node)
    return child_plan_id is not None and (
        _worker_need(connection, child_plan_id) is not None
        or (projections.open_delegated_work(connection, child_plan_id) and _worker_is_working(connection, node))
    )


def _worker_plan_id(connection, node) -> str | None:
    """The plan of the worker this node is handed to, if it has one."""
    if node["spawned_thread_id"] is None:
        return None
    plan = connection.execute(
        """SELECT id FROM plans
           WHERE owner_kind='thread' AND owner_id=? AND parent_plan_id=?""",
        (node["spawned_thread_id"], node["plan_id"]),
    ).fetchone()
    return None if plan is None else str(plan["id"])


def _worker_need(connection, child_plan_id: str) -> str | None:
    """What the worker is blocked on its parent for.

    A worker blocked on its parent is idle by design: its need, not its Turn,
    says the work is unfinished (N3), so no verdict stands it down.
    """
    from plans import delegation_needs

    return connection.execute(
        f"SELECT {delegation_needs.open_reason_sql('?')} AS reason", (child_plan_id,),
    ).fetchone()["reason"]


def _worker_is_working(connection, node) -> bool:
    """The step's own wait decides, so accept and the plan display never disagree."""
    from plans import wait_causes

    plan = connection.execute(
        "SELECT * FROM plans WHERE id=?", (node["plan_id"],),
    ).fetchone()
    causes = wait_causes.delegation_causes([(node, plan)], db=connection)
    return any(cause.get("child_active") for cause in causes.get(str(node["id"]), ()))


def _require_dependencies_settled(connection, node) -> None:
    # The node's own edges only, like its own holds and watches below. An
    # edge an open ancestor hands down (``node_waits``) orders when its steps
    # start; it stays the ancestor's to settle, so the person's Mark done on
    # one step still accepts it while its siblings keep waiting. The
    # prerequisite reads as waits read it (#3145), so a workflow run that
    # completed meets the edge here as it does for admission (#4208).
    state = node_waits.prerequisite_state_sql(connection, "required")
    unmet = connection.execute(
        f"""SELECT 1 FROM plan_node_dependencies d
           JOIN plan_nodes required ON required.id=d.depends_on_node_id
           WHERE d.node_id=?
             AND {state} NOT IN ('accepted','accepted_with_followup')
           LIMIT 1""",
        (node["id"],),
    ).fetchone()
    if unmet is not None:
        raise service.PlanError("acceptance requires all required work to be settled")


def _require_no_active_causes(connection, node) -> None:
    hold = connection.execute(
        """SELECT kind FROM plan_node_holds
           WHERE node_id=? AND cleared_at IS NULL
           ORDER BY CASE kind WHEN 'blocked' THEN 0 ELSE 1 END LIMIT 1""",
        (node["id"],),
    ).fetchone()
    if hold is not None and hold["kind"] == "blocked":
        raise service.PlanError("acceptance has unresolved blocking findings")
    if hold is not None:
        raise service.PlanError("acceptance has an unresolved pause hold")
    if node_waits.has_armed_watch(connection, node["id"]):
        raise service.PlanError("acceptance has an unresolved active watch")


def require_acceptance_verification(
    connection: sqlite3.Connection,
    node,
    *,
    verification_result: str | None,
    verified_by: str | None,
    actor_id: str | None = None,
    provenance: str = "plan_service",
) -> None:
    """Require current evidence and every structural obligation to be settled.

    Two obligations this verdict settles itself: the workflow runs beneath it
    that completed, and the steps a worker returned for it. ``actor_id`` and
    ``provenance`` are what those acceptances record.
    """

    if verification_result != "passed" or not service._required_text(
        verified_by or "", "verified by"
    ):
        raise service.PlanError("acceptance requires a passed verification result")
    _require_current_evidence(connection, node)
    _accept_runs(
        connection, _require_children_settled(connection, node),
        actor_id=actor_id, provenance=provenance, verified_by=str(verified_by),
    )
    _settle_delegated_work(
        connection, node, actor_id=actor_id, provenance=provenance,
        verified_by=str(verified_by),
    )
    _require_dependencies_settled(connection, node)
    _require_no_active_causes(connection, node)
