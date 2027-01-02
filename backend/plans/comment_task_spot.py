"""Where a page's task lands in its plan: with the page's work.

Plan order is priority, and the newest thing is not first: a task opened by
comments on a document takes its place right after the task that owns that
document in the recipient's plan, not at the top and not wherever the plan
ends. At that spot the person's own comment tasks come before ones opened by
another agent's comments, each kind oldest first.

The owning task is the owner registration's origin node (the task the document
was registered for), else the task a send-back retired the document's
registration from, else the newest task in the plan that took the document as
a result, else the newest task that asked the person to review the document.
The first three are the document's work: when that task was sent back, or the
item that holds it was, the document belongs to the newest task of its revision
chain. A send-back carries work on in the same plan, as the judged task's
revision, or, for the steps a delegated worker had settled under the hand-over
that was judged, as the ``Revise:`` step in the worker's own plan
(``plans.revision_walk``). A chain
whose newest task was closed or archived leaves the document to the task it
started from, if that one is done and not closed, else to the next source. A
retired registration owns through a revision only, so a task that was accepted
with none gives nothing there. An ask to review the document is not the task's
work, so a send-back never moves it on.
A task inside a workflow run lands after the run, so the run's steps keep their
order. Finished work takes no new child, so when the owning task's parent is
finished the task lands after that parent instead, up to the first level that is
still open. With no owning task in the plan, the task goes in as its own item right
after the top-level item the recipient is working in now; with no current task
either, it goes last. Nothing here writes.
"""

from __future__ import annotations

import json

import plans.aggregates as aggregates
import plans.node_states as node_states
import plans.revision_walk as revision_walk
from plans.review_request_framing import REVIEW_PROVENANCE
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.node_retirement import NODE_RETIRED_EVENT

#: Comment-task kinds at a spot, in the order they sit after the owning task.
PERSON, AGENT, OTHER = 0, 1, 2

#: How a source answers once its task is settled: the newest task of its revision
#: chain and then the task itself, only that newest task, or only the task itself.
FOLLOWS, REVISION_ONLY, STAYS = "follows", "revision only", "stays"


def owning_node(db, plan_id: str, artifact_id: str):
    """Return the node in ``plan_id``'s work the document belongs to, or None.

    The newest task of a source's revision chain owns the document while it is in
    the plan's work. Otherwise the source's own task does, while that is: an open
    task has no revision, and a done one keeps its document unless its work was
    sent back. A task that is out of the work with no revision gives nothing.
    A task that asked the person to review the document (its ``attention`` link)
    owns it only when no task was registered for it or took it as a result.
    The sources are resolved together, so the number of statements does not grow
    with the number of links or of send-backs.
    """
    sources = _sources(db, plan_id, artifact_id)
    if not sources:
        return None
    first, mode = sources[0]
    if mode != REVISION_ONLY:
        # The usual case: the first source is open, and no chain is walked.
        row = _in_work(db, plan_id, [first]).get(first)
        if row is not None and row["state"] not in node_states._TERMINAL_STATES:
            return row
    ends = revision_walk.chain_ends(db, [node_id for node_id, mode in sources if mode != STAYS])
    working = _in_work(db, plan_id, [*(node_id for node_id, _mode in sources), *ends.values()])
    for node_id, mode in sources:
        end = ends.get(node_id, node_id)
        if end != node_id and end in working:
            return working[end]
        if mode != REVISION_ONLY and node_id in working:
            return working[node_id]
    return None


def _sources(db, plan_id: str, artifact_id: str) -> list[tuple[str, str]]:
    """The tasks a document may belong to, in the order they own it.

    Each comes with how it answers when its task is out of the plan's work. The
    registration's origin node and the tasks that took the document as a
    ``result`` are the document's work, so a send-back carries them on to their
    newest revision. A registration a send-back retired still names the task it
    retired it from, which is where the work went on from: only that task's
    newest revision can own the document. An ask to review the document is not
    the task's work, and never moves on.
    """
    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    registered = db.execute(
        f"""SELECT n.id AS node_id FROM artifact_registrations r JOIN plan_nodes n ON n.id=r.origin_plan_node_id
             WHERE r.artifact_id=? AND n.plan_id=? AND r.retired_at IS NULL
               AND r.relationship_state IN ({marks})
             ORDER BY CASE r.relationship_state WHEN 'owner-pinned' THEN 0 ELSE 1 END, r.updated_at DESC""",
        (artifact_id, plan_id, *OWNER_REGISTRATION_STATES),
    ).fetchall()
    sources = [(str(row["node_id"]), FOLLOWS) for row in registered]
    if not sources:
        # The row is retired, and a hand-off that shows it again rebinds it to no
        # task, so the event that retired it is what still names the work.
        retired = _retired_from(db, plan_id, artifact_id)
        if retired is not None:
            sources.append((retired, REVISION_ONLY))
    linked = db.execute(
        """SELECT n.id AS node_id, l.role AS role FROM plan_node_artifact_links l
            JOIN plan_nodes n ON n.id=l.node_id
            WHERE l.artifact_id=? AND l.role IN ('result','attention') AND n.plan_id=?
            ORDER BY CASE l.role WHEN 'result' THEN 0 ELSE 1 END, l.created_at DESC, n.id DESC""",
        (artifact_id, plan_id),
    ).fetchall()
    sources.extend(
        (str(row["node_id"]), FOLLOWS if row["role"] == "result" else STAYS) for row in linked
    )
    return sources


def _retired_from(db, plan_id: str, artifact_id: str) -> str | None:
    """The task the newest retirement of this document's registration names.

    A task that settles stamps every registration it owned and records the
    closing event that did it (``registry.node_retirement``), so the task stays
    named here whatever the row went on to. Only a settlement of a task that
    owned the document counts, and only its newest event: an older one names
    work a later registration has taken over.
    """
    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    row = db.execute(
        f"""SELECT task.id AS node_id FROM artifact_registration_events e
              JOIN plan_node_events closing ON closing.id=e.causal_event_id
              JOIN plan_nodes task ON task.id=closing.node_id
             WHERE e.artifact_id=? AND e.event_type=? AND e.old_relationship_state IN ({marks})
               AND task.plan_id=?
             ORDER BY e.created_at DESC, e.rowid DESC LIMIT 1""",
        (artifact_id, NODE_RETIRED_EVENT, *OWNER_REGISTRATION_STATES, plan_id),
    ).fetchone()
    return None if row is None else str(row["node_id"])


def _in_work(db, plan_id: str, node_ids: list[str]) -> dict:
    """The rows, by id, of the tasks that are in the plan's work.

    A task is out of it when it, or a task above it, is closed or archived.
    """
    rows = db.execute(
        f"""SELECT n.* FROM plan_nodes n
             WHERE n.id IN (SELECT value FROM json_each(?)) AND +n.plan_id=?
             AND {node_states.in_work_sql('n')} AND {node_states.outside_retired_branch_sql('n')}""",
        (json.dumps(node_ids), plan_id),
    ).fetchall()
    return {str(row["id"]): row for row in rows}


def owner_outside_runs(db, plan_id: str, artifact_id: str):
    """The owning node, climbed out of workflow runs as placement does, or None."""
    owner = owning_node(db, plan_id, artifact_id)
    return None if owner is None else _outside_runs(db, owner)


def _outside_runs(db, node, *, finished: bool = False):
    """Climb out of workflow runs: a run's steps are its own sequence.

    With ``finished``, climb out of finished parents too: they take no new child
    (``plans.node_creation``).
    """
    while node["parent_id"] is not None:
        parent = db.execute("SELECT * FROM plan_nodes WHERE id=?", (node["parent_id"],)).fetchone()
        if parent is None:
            break
        settled = finished and parent["state"] in node_states._TERMINAL_STATES
        if parent["workflow_ref"] is None and not settled:
            break
        node = parent
    return node


def _kind(db, node_id: str) -> int:
    """Whether a sibling is a person's comment task, another agent's, or other work."""
    batch = db.execute(
        "SELECT author_kind FROM doc_feedback_batches WHERE delivered_node_id=? ORDER BY created_at LIMIT 1",
        (node_id,),
    ).fetchone()
    if batch is not None:
        return PERSON if batch["author_kind"] == "user" else AGENT
    review = db.execute(
        "SELECT 1 FROM plan_node_artifact_links WHERE node_id=? AND provenance=? LIMIT 1",
        (node_id, REVIEW_PROVENANCE),
    ).fetchone()
    return AGENT if review is not None else OTHER


def _current_item(db, plan_id: str):
    """The top-level item holding the plan owner's current task, or None."""
    from plans import related_work, selection_validity

    plan = db.execute("SELECT owner_kind, owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if plan is None or plan["owner_kind"] != "thread":
        return None
    selection = selection_validity.attributed_selection(db, str(plan["owner_id"]))
    if selection is None:
        return None
    item = related_work.top_level(db, str(selection["node_id"]))
    row = None if item is None else db.execute("SELECT * FROM plan_nodes WHERE id=?", (item,)).fetchone()
    return row if row is not None and str(row["plan_id"]) == plan_id else None


def spot(db, plan_id: str, artifact_id: str, *, person: bool) -> tuple[bool, str | None, int | None]:
    """Return ``(placed, parent_id, position)`` for a new comment task.

    ``placed`` False means no owning task and no current task: append as before.
    Otherwise create it under ``parent_id`` at ``position`` among that parent's
    open children (the position ``plans.node_creation`` takes), or last there
    when it is None.
    """
    owner = owning_node(db, plan_id, artifact_id)
    owner = _current_item(db, plan_id) if owner is None else _outside_runs(db, owner, finished=True)
    if owner is None:
        return False, None, None
    # Beside its owner, as the owner's next sibling.
    parent_id = owner["parent_id"]
    siblings = db.execute(
        "SELECT id, order_key FROM plan_nodes WHERE plan_id=? AND parent_id IS ? "
        f"AND {aggregates.open_siblings_sql(db)} ORDER BY order_key, id",
        (plan_id, parent_id),
    ).fetchall()
    mark = (owner["order_key"], str(owner["id"]))
    # A person's comment task goes after the person's ones already there; another
    # agent's goes after every comment task already there.
    last = PERSON if person else AGENT
    for position, sibling in enumerate(siblings):
        if (sibling["order_key"], str(sibling["id"])) <= mark:
            continue
        if _kind(db, str(sibling["id"])) > last:
            return True, parent_id, position
    return True, parent_id, None
