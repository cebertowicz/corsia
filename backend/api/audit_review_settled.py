"""Which accepted steps another node's verdict settled, for ``api.audit_review_rounds``.

Accepting a delegated step also accepts each step its worker returned, in the same write
and with the same reviewer (``review_verification._settle_delegated_work``), just before
the step's own transition (``service._transition`` settles them, then writes its event);
a failed scripted review accepts the reviewer's returned steps in its send-back's write
(``rejection._settle_returned``), and that send-back records no reviewer.

One worker plan can be attached to several nodes over time: a restarted review moves it
to the revision (``WAKE_REVIEW_FAILED``), and an accepted step's worker can be handed
another step (``hierarchy.attaching_nodes``). So both matches look at every node that
ever attached the plan. An acceptance matches the first acceptance on those nodes after
it, by identity; a send-back matches by its write.
"""

from __future__ import annotations

import sqlite3

from plans.public import ACCEPTED_STATES, delegation_edge_sql

_ACCEPTED = ",".join(f"'{state}'" for state in sorted(ACCEPTED_STATES))


def verdict_reviewer_sql(event: str) -> str:
    """Who an event's verdict was given by: its recorded verifier, else its actor.

    ``service._transition`` folds ``verified_by`` into the payload, so an acceptance
    always has one; a scripted reviewer verdict leaves the actor None and names the
    reviewer there.
    """
    return (f"COALESCE(CASE WHEN json_valid({event}.payload_json) "
            f"THEN json_extract({event}.payload_json,'$.verified_by') END, {event}.actor_id)")


def _acceptances(alias: str, nodes: str) -> str:
    """Each node's acceptance events, as ``(node_id, seq, reviewer, actor_id)`` rows."""
    return (
        f"SELECT {alias}.node_id AS node_id, {alias}.rowid AS seq, {verdict_reviewer_sql(alias)} AS reviewer, "
        f"{alias}.actor_id AS actor_id "
        f"FROM plan_node_events {alias} INDEXED BY idx_plan_node_events_node "
        f"WHERE {alias}.node_id IN ({nodes}) AND {alias}.event='state_transition' "
        f"AND {alias}.new_state IN ({_ACCEPTED})"
    )


#: Every node that ever attached these worker plans: the verdict that settled a step can
#: sit on a node the plan is no longer attached to.
_ATTACHING_SQL = (
    "SELECT DISTINCT p.id AS child_plan_id, n.id AS node_id\n"
    "    FROM plans p JOIN plan_nodes n ON " + delegation_edge_sql('n', 'p') + "\n"
    "    JOIN plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    "      ON e.node_id=n.id AND e.event='spawned_thread_attached' AND json_valid(e.payload_json)\n"
    "     AND json_extract(e.payload_json,'$.child_plan_id')=p.id\n"
    "   WHERE p.parent_plan_id IS NOT NULL AND p.id IN ({plans})"
)

#: Each send-back on these nodes, as the event rows its one write spans: from its
#: ``review_rejected`` to the ``revision_created`` on the revision that write opened
#: (``rejection.reject_submission`` writes the returned steps' verdicts between them).
_SEND_BACK_WRITES_SQL = (
    "SELECT e.node_id AS node_id, e.rowid AS opened,\n"
    "       (SELECT min(rc.rowid) FROM plan_nodes r INDEXED BY idx_plan_nodes_follow_up\n"
    "          JOIN plan_node_events rc INDEXED BY idx_plan_node_events_node\n"
    "            ON rc.node_id=r.id AND rc.event='revision_created'\n"
    "         WHERE r.follow_up_of=e.node_id AND rc.rowid>e.rowid) AS closed\n"
    "  FROM plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    " WHERE e.node_id IN ({nodes}) AND e.event='review_rejected'"
)


def settled_by_this_verdict(db: sqlite3.Connection, accepted: list[dict]) -> dict[str, str]:
    """Map each accepted task to the node whose verdict settled it, when that is one.

    Both kinds of verdict are looked for on every node that ever attached the step's
    worker plan (see the module docstring). A delegated acceptance is the first
    acceptance on those nodes after the step's own, with the same reviewer and actor; a
    send-back records no reviewer, so its write is the match.
    """
    child_plans = sorted({str(row["plan_id"]) for row in accepted})
    if not child_plans:
        return {}
    marks = ",".join("?" for _ in child_plans)
    attaching: dict[str, set[str]] = {}
    for row in db.execute(_ATTACHING_SQL.format(plans=marks), child_plans):
        attaching.setdefault(str(row["child_plan_id"]), set()).add(str(row["node_id"]))
    if not attaching:
        return {}
    node_ids = sorted(set().union(*attaching.values()))
    node_marks = ",".join("?" for _ in node_ids)
    verdicts: dict[str, list[tuple[int, str, str]]] = {}
    for row in db.execute(_acceptances("e", node_marks), node_ids):
        verdicts.setdefault(str(row["node_id"]), []).append(
            (int(row["seq"]), str(row["reviewer"] or ""), str(row["actor_id"] or "")))
    writes: dict[str, list[tuple[int, int]]] = {}
    for row in db.execute(_SEND_BACK_WRITES_SQL.format(nodes=node_marks), node_ids):
        if row["closed"] is not None:
            writes.setdefault(str(row["node_id"]), []).append(
                (int(row["opened"]), int(row["closed"])))
    settled: dict[str, str] = {}
    by_task = {str(row["task_id"]): row for row in accepted}
    for task_id, row in by_task.items():
        nodes = attaching.get(str(row["plan_id"]))
        if not nodes:
            continue
        seq = int(row["settled_seq"])
        following = min(((at, node, reviewer, actor) for node in nodes
                         for at, reviewer, actor in verdicts.get(node, ()) if at > seq), default=None)
        if following is not None and following[2:] == (str(row["reviewer"] or ""),
                                                       str(row["actor_id"] or "")):
            settled[task_id] = following[1]
            continue
        for node in sorted(nodes):
            if any(opened < seq < closed for opened, closed in writes.get(node, ())):
                settled[task_id] = node
                break
    return settled
