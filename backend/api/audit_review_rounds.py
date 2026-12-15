"""Review rounds per gate kind: how many attempts a task took before it was accepted.

A round is one attempt in a task's revision chain, so this counts the chains that
already exist (``api.measurement_chain.revision_attempts``) over the plan events already
recorded. Nothing here records, stores or indexes anything: it reads.

Two facts come from the plan code's own rules, not from this module's guesswork:

* Who gave a verdict is what the verdict recorded. ``service._transition`` writes
  ``verified_by`` into the transition payload and every acceptance carries one
  (``review_verification.require_acceptance_verification`` refuses one without it), and
  the scripted reviewer verdict (``review_settle.settle``) writes the actor as None and
  the reviewer in that payload. So the payload is the record and the actor is the
  fallback. A person is ``plans.public.is_user_audit_id``; an agent is a thread id
  present in ``threads``, never a prefix guess. A scripted send-back writes
  ``review_rejected`` with no actor, and whether it was a review at all is the author's
  rule ``plans.public.settled_by_review`` over the step's creation payload.
* A step the parent's verdict settled is not a second task. Accepting a delegated step
  also accepts each step the worker returned, in the same write, with the same reviewer
  (``review_verification._settle_delegated_work``); a failed scripted review accepts
  the reviewer's returned steps in its send-back's write (``rejection._settle_returned``).
  Counting both would count one verdict twice. A step whose worker plan is attached to a
  node -- by the newest-attachment rule ``measurement_chain`` uses -- and that carries
  its acceptance, or was accepted in its send-back write, belongs to it. A worker's own
  verdicts on its own sub-delegations carry the worker's identity and still count.

``no_review`` is work its own reviewer put up for review: settled with no review step,
the agent's or the person's own Mark done or own acceptance. The record already says
when that happens -- ``mark_done`` and an accept on active work run ``request_review``
and then the acceptance as one identity (``boundary_dispatch._submit_finished_work``),
so the reviewer matches the actor on that task's newest transition into
``review_requested``. A delegated node goes up for review with no actor, and a worker's
step the parent accepts was submitted by the worker, so neither is a self-acceptance.

Minutes are not available. Only chat time is recorded, so this reports rounds and
counts, never the time a review took, and it never estimates one.
"""

from __future__ import annotations

import json
import sqlite3

from api.measurement_chain import revision_attempts
from plans.public import (
    ACCEPTED_STATES, TERMINAL_STATES, is_user_audit_id, newest_attachment_sql, settled_by_review,
)

#: Who reviewed the work, read from what the verdict recorded.
KIND_PERSON = "person_review"
KIND_AGENT = "agent_review"
#: Settled with no review step: the agent's or the person's own Mark done or own acceptance.
KIND_NO_REVIEW = "no_review"
#: A workflow acceptance-gate step, one kind each, named by its workflow and step.
KIND_WORKFLOW = "workflow_gate"
#: A verdict this record does not say a person or an agent gave, named by its verifier.
KIND_OTHER = "other"

#: The round buckets: exact counts to 3, and everything above them.
ROUNDS_BUCKETS = (1, 2, 3, "4_plus")
#: What a reviewed node's state was while its reviewer held it.
REVIEWED = "review_requested"
#: How many ids one ``IN (...)`` reads carries: the same bound the plans readers use.
_ID_CHUNK = 400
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


def _reviewer(event: str) -> str:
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
        f"SELECT {alias}.node_id AS node_id, {alias}.rowid AS seq, {_reviewer(alias)} AS reviewer, "
        f"{alias}.actor_id AS actor_id "
        f"FROM plan_node_events {alias} INDEXED BY idx_plan_node_events_node "
        f"WHERE {alias}.node_id IN ({nodes}) AND {alias}.event='state_transition' "
        f"AND {alias}.new_state IN ({_ACCEPTED})"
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


#: Acceptances in the window, each with the rounds its chain took and where its own
#: acceptance falls in the node's event order. A task counts once, at the acceptance
#: that settled it, however many attempts came before it.
_ACCEPTED_SQL = (
    _SCOPE + ",\n    accepted(task_id, actor_id, reviewer, plan_id, workflow_ref,"
    " workflow_step, settled_at, settled_seq, payload) AS (\n"
    "      SELECT t.task_id, t.actor_id, t.reviewer, n.plan_id, n.workflow_ref,\n"
    "             n.workflow_step, t.settled_at, t.settled_seq,\n"
    f"             {_CREATED.format(node='n.id')} AS payload\n"
    "      FROM (SELECT e.node_id AS task_id, e.actor_id, " + _reviewer("e") + " AS reviewer,\n"
    "                   e.created_at AS settled_at, e.rowid AS settled_seq\n"
    "            FROM plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    f"            WHERE e.event='state_transition' AND e.new_state IN ({_ACCEPTED}) "
    f"AND {_window('e.created_at')}) t\n"
    "      JOIN plan_nodes n ON n.id=t.task_id AND n.kind='task'\n"
    "      JOIN owned_plans o ON o.id=n.plan_id\n"
    "    ),\n"
    + revision_attempts('attempts', 'SELECT a.task_id, a.task_id FROM accepted a') + ",\n"
    "    rounds AS (SELECT task_id, count(*) AS rounds FROM attempts GROUP BY task_id)\n"
    "    SELECT a.task_id, a.actor_id, a.reviewer, a.plan_id, a.workflow_ref,\n"
    "      a.workflow_step, a.settled_at, a.settled_seq, a.payload, r.rounds\n"
    "      FROM rounds r JOIN accepted a ON a.task_id=r.task_id"
)

#: The submissions these tasks went up for review on: each one's transitions into
#: ``review_requested``, in the node's own event order.
_SUBMITTED_SQL = (
    "SELECT e.node_id AS task_id, e.actor_id, e.created_at, e.rowid\n"
    "  FROM plan_node_events e INDEXED BY idx_plan_node_events_node\n"
    " WHERE e.node_id IN ({marks}) AND e.event='state_transition' AND e.new_state=?"
)

#: The worker plans among those acceptances, and the one node each is attached to: the
#: plan hierarchy's own newest-attachment rule, the one ``measurement_chain`` reads.
_ATTACHMENT_SQL = (
    "SELECT p.id AS child_plan_id, " + newest_attachment_sql('p') + " AS owner_node\n"
    "    FROM plans p WHERE p.parent_plan_id IS NOT NULL AND p.id IN ({plans})"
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

#: Chains sent back in the window whose newest attempt is not settled: sent back, and
#: still open. The send-back is the review the work waits on now, so no ``no_review``
#: branch reads here; who gave it is what it recorded, and ``settled_by_review`` places
#: the scripted ones, which record no actor.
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
    "    open_chain(task_id, actor_id, workflow_ref, workflow_step, payload) AS (\n"
    "      SELECT nu.task_id, nu.actor_id, n.workflow_ref, n.workflow_step,\n"
    f"             {_CREATED.format(node='n.id')} AS payload\n"
    "      FROM newest nu JOIN plan_nodes n ON n.id=nu.task_id\n"
    "    )\n"
    "    SELECT task_id, actor_id, workflow_ref, workflow_step, payload FROM open_chain"
)


def _row(kind: str, workflow_ref, workflow_step, gate_mode, verifier) -> dict:
    return {
        "kind": kind, "workflow_ref": workflow_ref, "workflow_step": workflow_step,
        "gate_mode": gate_mode, "verifier": verifier, "accepted": 0, "first_round": 0,
        "rounds_total": 0, **{f"rounds_{bucket}": 0 for bucket in ROUNDS_BUCKETS},
        "still_open_after_send_back": 0,
    }


def _bucket(rounds: int) -> str:
    return "4_plus" if rounds >= 4 else str(rounds)


def _threads(db: sqlite3.Connection, reviewers) -> set[str]:
    """The reviewers among these ids that are threads: an agent's audit id is a thread's."""
    found: set[str] = set()
    ids = sorted({str(value) for value in reviewers if value})
    for start in range(0, len(ids), _ID_CHUNK):
        marks = ",".join("?" for _ in ids[start:start + _ID_CHUNK])
        found |= {str(row[0]) for row in
                  db.execute(f"SELECT id FROM threads WHERE id IN ({marks})",
                             ids[start:start + _ID_CHUNK])}
    return found


def _created(payload) -> dict:
    try:
        parsed = json.loads(payload) if payload else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def read_review_rounds(db: sqlite3.Connection, user_id: str, since: str, until: str,
                       limit: int) -> list[dict]:
    """Return one row per gate kind for the tasks this user's plans accepted in the window.

    ``accepted`` counts tasks whose acceptance landed in the window, by the plan code's
    own accepted states; ``first_round`` those with no send-back before it; the
    ``rounds_`` fields count them by how many attempts their chain took, and always sum
    to ``accepted``. ``still_open_after_send_back`` counts tasks sent back in the window
    whose newest attempt is not settled yet, so it sits outside that sum. ``verifier``
    names the id on an ``other`` row, so what landed there can be listed.
    """
    params = {"user_id": user_id, "since": since, "until": until}
    accepted = [dict(row) for row in db.execute(_ACCEPTED_SQL, params)]
    kinds: dict[tuple, dict] = {}

    def row_for(kind, workflow_ref, workflow_step, gate_mode, verifier=None) -> dict:
        # Only a workflow gate is a kind per step; ``other`` is one row per verifier.
        if kind != KIND_WORKFLOW:
            workflow_ref = workflow_step = gate_mode = None
        key = (kind, workflow_ref, workflow_step, gate_mode, verifier)
        return kinds.setdefault(key, _row(kind, workflow_ref, workflow_step, gate_mode, verifier))

    counts = _settled_by_this_verdict(db, accepted)
    agent_threads = _agent_threads(db, accepted)
    own = _self_accepted(db, accepted)
    for row in accepted:
        if counts.get(row["task_id"]) is not None:
            continue  # this acceptance settled the node its worker plan is attached to
        created = _created(row["payload"])
        gate_mode = created.get("workflow_gate_mode")
        kind, verifier = _kind_of(row["reviewer"], created, threads=agent_threads,
                                  reviewed=False, self_accepted=row["task_id"] in own)
        target = row_for(kind, row["workflow_ref"], row["workflow_step"], gate_mode, verifier)
        target["accepted"] += 1
        target["rounds_total"] += row["rounds"]
        target[f"rounds_{_bucket(row['rounds'])}"] += 1
        if row["rounds"] == 1:
            target["first_round"] += 1

    open_rows = [dict(row) for row in db.execute(_OPEN_SQL, params)]
    open_threads = _agent_threads(db, open_rows)
    for row in open_rows:
        created = _created(row["payload"])
        gate_mode = created.get("workflow_gate_mode")
        kind, verifier = _kind_of(row["actor_id"], created, threads=open_threads,
                                  reviewed=True, self_accepted=False)
        row_for(kind, row["workflow_ref"], row["workflow_step"], gate_mode, verifier)[
            "still_open_after_send_back"] += 1

    rows = sorted(
        kinds.values(),
        key=lambda row: (-row["accepted"], row["kind"], str(row["workflow_ref"]),
                         str(row["workflow_step"]), str(row["gate_mode"]), str(row["verifier"])),
    )
    return rows[:limit]


def _agent_threads(db: sqlite3.Connection, rows) -> set[str]:
    """The reviewer ids among these rows that are threads, read once for the whole window."""
    return _threads(db, [row.get("reviewer") or row.get("actor_id") for row in rows])


def _kind_of(reviewer, created: dict, *, threads: set[str], reviewed: bool,
             self_accepted: bool) -> tuple[str, str | None]:
    """The gate kind of one verdict, and the verifier id when nothing places it.

    A workflow gate step is a kind of its own however it was answered, so that branch
    comes first. Work its reviewer put up for review itself is no review at all, so
    that branch comes next. Otherwise what the verdict recorded decides: a person is the
    plans owner's own rule, an agent is a thread this record holds, and a step whose
    verdict is its reviewer's own (``settled_by_review``) was reviewed by the reviewer of
    that step even where the scripted send-back recorded no actor. A code-named verifier
    -- ``system:document.review_request``, ``system:document.feedback_batch`` -- lands in
    ``other`` with its id named, rather than being counted as someone's work.
    """
    if created.get("workflow_gate") == GATE_ACCEPTANCE:
        return KIND_WORKFLOW, None
    if self_accepted:
        return KIND_NO_REVIEW, None
    if reviewer:
        if is_user_audit_id(str(reviewer)):
            return KIND_PERSON, None
        if str(reviewer) in threads:
            return KIND_AGENT, None
        return KIND_OTHER, str(reviewer)
    if reviewed and settled_by_review(created):
        return KIND_AGENT, None
    return KIND_OTHER, None


def _self_accepted(db: sqlite3.Connection, accepted: list[dict]) -> set[str]:
    """The tasks whose reviewer is also who put them up for review.

    Settling work you did yourself is one identity on both sides: ``mark_done``, and an
    accept on active work, run ``request_review`` and then the acceptance as the same
    actor (``boundary_dispatch._submit_finished_work``), and a request followed later by
    your own accept records the same. So the reviewer matches the actor on that task's
    newest transition into ``review_requested`` before the acceptance.

    A delegated node goes up for review with no actor (``plan.delegation_harvest``), and
    a worker's step the parent accepts was submitted by the worker, so neither matches.
    """
    task_ids = sorted({str(row["task_id"]) for row in accepted})
    settled: set[str] = set()
    for start in range(0, len(task_ids), _ID_CHUNK):
        chunk = task_ids[start:start + _ID_CHUNK]
        marks = ",".join("?" for _ in chunk)
        submissions: dict[str, list[tuple[str, int, str | None]]] = {}
        for row in db.execute(_SUBMITTED_SQL.format(marks=marks), [*chunk, REVIEWED]):
            submissions.setdefault(str(row["task_id"]), []).append(
                (str(row["created_at"]), int(row["rowid"]), row["actor_id"]))
        for row in accepted:
            reviewer = row["reviewer"]
            if reviewer is None or str(row["task_id"]) not in submissions:
                continue
            before = [item for item in submissions[str(row["task_id"])]
                      if (item[0], item[1]) < (str(row["settled_at"]), int(row["settled_seq"]))]
            if before and max(before)[2] == reviewer:
                settled.add(str(row["task_id"]))
    return settled


def _settled_by_this_verdict(db: sqlite3.Connection, accepted: list[dict]) -> dict[str, str]:
    """Map each accepted task to the node whose verdict settled it, when that is one.

    A delegated acceptance also accepts the steps its worker returned, in the same write
    and with the same reviewer. A failed scripted review accepts them in its send-back's
    write, which records no reviewer on the send-back itself, so there the write is the
    match. Those steps belong to the node their worker plan is attached to, so they are
    not tasks of their own here. A worker's own verdict on its own sub-delegation carries
    the worker's identity, outside that write, and stays.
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
    writes: dict[str, list[tuple[int, int]]] = {}
    for row in db.execute(_SEND_BACK_WRITES_SQL.format(nodes=owner_marks), owner_ids):
        if row["closed"] is not None:
            writes.setdefault(str(row["node_id"]), []).append((int(row["opened"]), int(row["closed"])))
    by_task = {str(row["task_id"]): row for row in accepted}
    for task_id, row in by_task.items():
        owner = owners.get(str(row["plan_id"]))
        if owner is None:
            continue
        verdict = newest.get(owner)
        if verdict is not None and verdict[1:] == (str(row["reviewer"] or ""), str(row["actor_id"] or "")):
            settled[task_id] = owner
        elif any(opened < int(row["settled_seq"]) < closed for opened, closed in writes.get(owner, ())):
            settled[task_id] = owner
    return settled