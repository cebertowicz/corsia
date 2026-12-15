"""Which accepted steps another node's verdict settled, for ``api.audit_review_rounds``.

Accepting a delegated step also accepts each step its worker returned, in the same write
and with the same reviewer (``review_verification._settle_delegated_work``); a failed
scripted review accepts the reviewer's returned steps in its send-back's write
(``rejection._settle_returned``), and that send-back records no reviewer. So an
acceptance matches by identity on the node its worker plan is attached to now (the
newest-attachment rule ``measurement_chain`` uses), and a send-back matches by its write
on any node that ever attached the plan: the author restarts a failed review on its
revision with the same reviewer (``WAKE_REVIEW_FAILED``), which attaches the plan there,
while the earlier round's steps were settled by the earlier send-back.
"""

from __future__ import annotations

import sqlite3

from plans.public import ACCEPTED_STATES, delegation_edge_sql, newest_attachment_sql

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


#: The worker plans among those acceptances, and the one node each is attached to: the
#: plan hierarchy's own newest-attachment rule, the one ``measurement_chain`` reads.
_ATTACHMENT_SQL = (
    "SELECT p.id AS child_plan_id, " + newest_attachment_sql('p') + " AS owner_node\n"
    "    FROM plans p WHERE p.parent_plan_id IS NOT NULL AND p.id IN ({plans})"
)

#: Every node that ever attached these worker plans: a send-back's write can sit on a
#: node the newest-attachment rule no longer names.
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

    A delegated acceptance matches by identity on the node the plan is attached to now;
    a send-back records no reviewer, so its write is the match, on any node that ever
    attached the plan (see the module docstring).
    """
    child_plans = sorted({str(row["plan_id"]) for row in accepted})
    if not child_plans:
        return {}
    marks = ",".join("?" for _ in child_plans)
    owners = {str(row["child_plan_id"]): str(row["owner_node"])
              for row in db.execute(_ATTACHMENT_SQL.format(plans=marks), child_plans)
              if row["owner_node"] is not None}
    if not owners:
        return {}
    owner_ids = sorted(set(owners.values()))
    owner_marks = ",".join("?" for _ in owner_ids)
    settled: dict[str, str] = {}
    newest: dict[str, tuple[int, str | None, str | None]] = {}
    for row in db.execute(_acceptances("e", owner_marks), owner_ids):
        rank = (int(row["seq"]), str(row["reviewer"] or ""), str(row["actor_id"] or ""))
        current = newest.get(str(row["node_id"]))
        if current is None or rank > current:
            newest[str(row["node_id"])] = rank
    attaching: dict[str, set[str]] = {}
    for row in db.execute(_ATTACHING_SQL.format(plans=marks), child_plans):
        attaching.setdefault(str(row["child_plan_id"]), set()).add(str(row["node_id"]))
    sent_back_ids = sorted(set().union(*attaching.values())) if attaching else []
    writes: dict[str, list[tuple[int, int]]] = {}
    if sent_back_ids:
        node_marks = ",".join("?" for _ in sent_back_ids)
        for row in db.execute(_SEND_BACK_WRITES_SQL.format(nodes=node_marks), sent_back_ids):
            if row["closed"] is not None:
                writes.setdefault(str(row["node_id"]), []).append(
                    (int(row["opened"]), int(row["closed"])))
    by_task = {str(row["task_id"]): row for row in accepted}
    for task_id, row in by_task.items():
        owner = owners.get(str(row["plan_id"]))
        if owner is None:
            continue
        verdict = newest.get(owner)
        if verdict is not None and verdict[1:] == (str(row["reviewer"] or ""), str(row["actor_id"] or "")):
            settled[task_id] = owner
            continue
        seq = int(row["settled_seq"])
        for node in sorted(attaching.get(str(row["plan_id"]), ())):
            if any(opened < seq < closed for opened, closed in writes.get(node, ())):
                settled[task_id] = node
                break
    return settled
