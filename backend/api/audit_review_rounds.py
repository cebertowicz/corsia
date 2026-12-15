"""Review rounds per gate kind: how many attempts a task took before it was accepted.

A round is one attempt in a task's revision chain, so this counts the chains that
already exist (``api.measurement_chain.revision_attempts``) over the plan events already
recorded. Nothing here records, stores or indexes anything: it reads.

Minutes are not available. Only chat time is recorded, so this reports rounds and
counts, never the time a review took, and it never estimates one.
"""

from __future__ import annotations

import sqlite3

from api.measurement_chain import revision_attempts
from plans.public import ACCEPTED_STATES, TERMINAL_STATES, is_user_audit_id

#: Who reviewed the work, read from the actor the plan code recorded on the verdict.
KIND_PERSON = "person_review"
KIND_AGENT = "agent_review"
#: Accepted with no review on the node: its actor settled its own active work.
KIND_NO_REVIEW = "no_review"
#: A workflow acceptance-gate step, one kind each, named by its workflow and step.
KIND_WORKFLOW = "workflow_gate"
#: A verdict the record does not say who gave.
KIND_OTHER = "other"

#: The round buckets: exact counts to 3, and everything above them.
ROUNDS_BUCKETS = (1, 2, 3, "4_plus")
#: What a reviewed node's state was while its reviewer held it.
REVIEWED = "review_requested"
#: A workflow step marked as an acceptance gate.
GATE_ACCEPTANCE = "acceptance"

_ACCEPTED = ",".join(f"'{state}'" for state in sorted(ACCEPTED_STATES))
_TERMINAL = ",".join(f"'{state}'" for state in sorted(TERMINAL_STATES))

#: The caller's own plans, scoped as ``infra.audit_plan_activity`` scopes them: the
#: threads this user owns, archived ones included, and the plans each thread owns.
_SCOPE = (
    "WITH owned_plans AS (SELECT p.id FROM threads t JOIN plans p "
    "ON p.owner_kind='thread' AND p.owner_id=t.id WHERE t.user_id=:user_id)"
)

#: A node's own creation payload, the one record of its workflow flags, read as
#: ``plans.gate_handoff_record`` reads it: the node's first ``node_created`` row. A
#: subquery rather than a join, so a node carrying more than one such row still counts once.
_CREATED = (
    "(SELECT c.payload_json FROM plan_node_events c INDEXED BY idx_plan_node_events_node "
    "WHERE c.node_id={node} AND c.event='node_created' ORDER BY c.created_at LIMIT 1)"
)


def _window(column: str) -> str:
    """The window over a stored event time: the text bound for the index, ``julianday()``
    for rows stored in another ISO form (``infra.audit_plan_activity._EVENT_WINDOW``)."""
    return (
        f"{column}>=:since AND {column}<:until "
        f"AND julianday({column})>=julianday(:since) AND julianday({column})<julianday(:until)"
    )


def _flags(payload: str) -> str:
    """A workflow step's gate and who checks it, out of its creation payload."""
    return f"{_gate(payload)}, {_gate_mode(payload)}"


def _gate(payload: str) -> str:
    return f"CASE WHEN json_valid({payload}) THEN json_extract({payload},'$.workflow_gate') END"


def _gate_mode(payload: str) -> str:
    return (f"CASE WHEN json_valid({payload}) "
            f"THEN json_extract({payload},'$.workflow_gate_mode') END")


def _kind_case(*, no_review: bool) -> str:
    """The gate kind of one chain: its workflow gate step, else who gave the verdict.

    A workflow gate step is a kind of its own however it was answered, so that branch
    comes first. Otherwise the recorded actor decides: ``is_user_audit_id`` is the plans
    owner's rule that tells a person's audit id from a thread's, and an actor of no kind
    at all leaves the verdict in ``other`` instead of guessing who reviewed it.
    """
    branches = [f"WHEN gate='{GATE_ACCEPTANCE}' THEN '{KIND_WORKFLOW}'"]
    if no_review:
        branches.append(f"WHEN prior_state IS NOT '{REVIEWED}' THEN '{KIND_NO_REVIEW}'")
    branches += [
        f"WHEN user_audit_id(actor_id) THEN '{KIND_PERSON}'",
        f"WHEN actor_id IS NOT NULL THEN '{KIND_AGENT}'",
        f"ELSE '{KIND_OTHER}' END",
    ]
    return "CASE " + " ".join(branches)


#: Acceptances in the window, each with the rounds its chain took. A task counts once,
#: at the acceptance that settled it, however many attempts came before it.
_ACCEPTED_SQL = (
    _SCOPE + ",\n    accepted(task_id, actor_id, prior_state, workflow_ref, workflow_step,"
    " gate, gate_mode) AS (\n"
    "      SELECT t.task_id, t.actor_id, t.prior_state, t.workflow_ref, t.workflow_step,\n"
    f"             {_flags('t.payload')}\n"
    "      FROM (SELECT n.id AS task_id, e.actor_id, e.prior_state, n.workflow_ref,"
    " n.workflow_step,\n"
    f"              {_CREATED.format(node='n.id')} AS payload\n"
    "            FROM plan_nodes n JOIN owned_plans o ON o.id=n.plan_id\n"
    "            JOIN plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    "              ON e.node_id=n.id AND e.event='state_transition'\n"
    f"              AND e.new_state IN ({_ACCEPTED}) AND {_window('e.created_at')}\n"
    "            WHERE n.kind='task') t\n    ),\n"
    + revision_attempts('attempts', 'SELECT a.task_id, a.task_id FROM accepted a') + ",\n"
    "    rounds AS (SELECT task_id, count(*) AS rounds FROM attempts GROUP BY task_id)\n"
    "    SELECT " + _kind_case(no_review=True) + " AS kind, a.workflow_ref, a.workflow_step,\n"
    "      a.gate_mode, r.rounds\n"
    "    FROM rounds r JOIN accepted a ON a.task_id=r.task_id"
)

#: Chains sent back in the window whose newest attempt is not settled: sent back, and
#: still open. The kind reads the send-back that is newest, since that is the review the
#: work waits on now, and a send-back is always a review, so no ``no_review`` branch here.
_OPEN_SQL = (
    _SCOPE + ",\n    chain_ends AS (\n"
    "      SELECT n.id FROM plan_nodes n JOIN owned_plans o ON o.id=n.plan_id\n"
    f"      WHERE n.kind='task' AND n.state NOT IN ({_TERMINAL})\n"
    "        AND NOT EXISTS (SELECT 1 FROM plan_nodes r WHERE r.follow_up_of=n.id\n"
    "          AND EXISTS (SELECT 1 FROM plan_node_events e\n"
    "            WHERE e.node_id=r.id AND e.event='revision_created'))\n    ),\n"
    + revision_attempts('ends_attempts', 'SELECT id, id FROM chain_ends') + ",\n"
    "    sent_back(task_id, actor_id, sent_at, seq) AS (\n"
    "      SELECT ea.task_id, e.actor_id, e.created_at, e.rowid FROM ends_attempts ea\n"
    "      JOIN plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    f"        ON e.node_id=ea.node_id AND e.event='review_rejected' AND {_window('e.created_at')}\n"
    "    ),\n"
    "    newest(task_id, actor_id) AS (\n"
    "      SELECT task_id, actor_id FROM (\n"
    "        SELECT sb.task_id, sb.actor_id,\n"
    "               ROW_NUMBER() OVER (PARTITION BY sb.task_id ORDER BY sb.sent_at DESC, sb.seq DESC) AS rn\n"
    "        FROM sent_back sb)\n"
    "      WHERE rn=1\n    ),\n"
    "    open_chain(task_id, actor_id, workflow_ref, workflow_step, gate, gate_mode) AS (\n"
    "      SELECT o.task_id, o.actor_id, o.workflow_ref, o.workflow_step,\n"
    f"             {_gate('o.payload')}, {_gate_mode('o.payload')}\n"
    "      FROM (SELECT nu.task_id, nu.actor_id, n.workflow_ref, n.workflow_step,\n"
    f"              {_CREATED.format(node='n.id')} AS payload\n"
    "            FROM newest nu JOIN plan_nodes n ON n.id=nu.task_id) o\n    )\n"
    "    SELECT " + _kind_case(no_review=False) + " AS kind, workflow_ref, workflow_step,\n"
    "      gate_mode\n"
    "    FROM open_chain"
)


def _row(kind: str, workflow_ref: str | None, workflow_step: str | None,
         gate_mode: str | None) -> dict:
    return {
        "kind": kind, "workflow_ref": workflow_ref, "workflow_step": workflow_step,
        "gate_mode": gate_mode, "accepted": 0, "first_round": 0, "rounds_total": 0,
        **{f"rounds_{bucket}": 0 for bucket in ROUNDS_BUCKETS},
        "still_open_after_send_back": 0,
    }


def _bucket(rounds: int) -> str:
    return "4_plus" if rounds >= 4 else str(rounds)


def read_review_rounds(db: sqlite3.Connection, user_id: str, since: str, until: str,
                       limit: int) -> list[dict]:
    """Return one row per gate kind for the tasks this user's plans accepted in the window.

    ``accepted`` counts tasks whose acceptance landed in the window, by the plan code's
    own accepted states; ``first_round`` those with no send-back before it; the
    ``rounds_`` fields count them by how many attempts their chain took, and always sum
    to ``accepted``. ``still_open_after_send_back`` counts tasks sent back in the window
    whose newest attempt is not settled yet, so it sits outside that sum.
    """
    db.create_function("user_audit_id", 1, is_user_audit_id, deterministic=True)
    params = {"user_id": user_id, "since": since, "until": until}
    kinds: dict[tuple, dict] = {}

    def row_for(kind: str, workflow_ref, workflow_step, gate_mode) -> dict:
        key = (kind, workflow_ref, workflow_step, gate_mode)
        return kinds.setdefault(key, _row(kind, workflow_ref, workflow_step, gate_mode))

    for row in db.execute(_ACCEPTED_SQL, params):
        target = row_for(row["kind"], row["workflow_ref"], row["workflow_step"], row["gate_mode"])
        target["accepted"] += 1
        target["rounds_total"] += row["rounds"]
        target[f"rounds_{_bucket(row['rounds'])}"] += 1
        if row["rounds"] == 1:
            target["first_round"] += 1
    for row in db.execute(_OPEN_SQL, params):
        row_for(row["kind"], row["workflow_ref"], row["workflow_step"],
                row["gate_mode"])["still_open_after_send_back"] += 1
    rows = sorted(
        kinds.values(),
        key=lambda row: (-row["accepted"], row["kind"], str(row["workflow_ref"]),
                         str(row["workflow_step"]), str(row["gate_mode"])),
    )
    return rows[:limit]