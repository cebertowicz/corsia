"""Where a page's task lands in its plan: with the page's work.

Plan order is priority, and the newest thing is not first: a task opened by
comments on a document takes its place right after the task that owns that
document in the recipient's plan, not at the top and not wherever the plan
ends. At that spot the person's own comment tasks come before ones opened by
another agent's comments, each kind oldest first.

The owning task is the owner registration's origin node (the task the document
was registered for), else the newest task in the plan that took the document as
a result, else the newest task that asked the person to review it. A task inside
a workflow run lands after the run, so the run's steps keep their order. With no
owning task in the plan, the task goes in as its own item right after the
top-level item the recipient is working in now; with no current task either, it
goes last. ``_parent`` is the one place that says whether the page's task goes
beside its owner or inside it. Nothing here writes.
"""

from __future__ import annotations

import plans.aggregates as aggregates
import plans.node_states as node_states
from plans.review_request_framing import REVIEW_PROVENANCE
from registry.identity_bridge import OWNER_REGISTRATION_STATES

#: Comment-task kinds at a spot, in the order they sit after the owning task.
PERSON, AGENT, OTHER = 0, 1, 2


def owning_node(db, plan_id: str, artifact_id: str):
    """Return the node in ``plan_id``'s work the document belongs to, or None.

    A task that asked the person to review the document (its ``attention`` link)
    owns it only when no task was registered for it or took it as a result.
    """
    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    in_work = f"{node_states.in_work_sql('n')} AND {node_states.outside_retired_branch_sql('n')}"
    row = db.execute(
        f"""SELECT n.* FROM artifact_registrations r JOIN plan_nodes n ON n.id=r.origin_plan_node_id
             WHERE r.artifact_id=? AND n.plan_id=? AND r.retired_at IS NULL
               AND r.relationship_state IN ({marks}) AND {in_work}
             ORDER BY CASE r.relationship_state WHEN 'owner-pinned' THEN 0 ELSE 1 END, r.updated_at DESC
             LIMIT 1""",
        (artifact_id, plan_id, *OWNER_REGISTRATION_STATES),
    ).fetchone()
    if row is not None:
        return row
    return db.execute(
        f"""SELECT n.* FROM plan_node_artifact_links l JOIN plan_nodes n ON n.id=l.node_id
            WHERE l.artifact_id=? AND l.role IN ('result','attention') AND n.plan_id=? AND {in_work}
            ORDER BY CASE l.role WHEN 'result' THEN 0 ELSE 1 END, l.created_at DESC, n.id DESC LIMIT 1""",
        (artifact_id, plan_id),
    ).fetchone()


def owner_outside_runs(db, plan_id: str, artifact_id: str):
    """The owning node, climbed out of workflow runs as placement does, or None."""
    owner = owning_node(db, plan_id, artifact_id)
    return None if owner is None else _outside_runs(db, owner)


def _outside_runs(db, node):
    """Climb out of workflow runs: a run's steps are its own sequence."""
    while node["parent_id"] is not None:
        parent = db.execute("SELECT * FROM plan_nodes WHERE id=?", (node["parent_id"],)).fetchone()
        if parent is None or parent["workflow_ref"] is None:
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


def _parent(owner) -> str | None:
    """The parent the page's task goes under: beside its owner, as the owner's next sibling.

    The one inside-or-beside choice. Inside would be ``owner["id"]`` here, except
    for an owner that is the person's own ask, which a page's task never goes inside.
    """
    return owner["parent_id"]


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
    owner = owner_outside_runs(db, plan_id, artifact_id)
    if owner is not None:
        parent_id = _parent(owner)
    else:
        owner = _current_item(db, plan_id)
        if owner is None:
            return False, None, None
        parent_id = None
    if parent_id != owner["parent_id"]:
        # Inside the owner, it is the owner's last step.
        return True, parent_id, None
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
