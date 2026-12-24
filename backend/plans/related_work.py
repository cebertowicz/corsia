"""Whether an agent's current task is related to a page's task.

Related work hears about the page now; unrelated work hears at its next break.
Two tasks are related when they sit under the same top-level item of one plan,
or when a dependency edge links any node on one task's ancestor chain (itself
included) to any node on the other's. A page's task also counts its owning
task (the task the page belongs to, ``plans.comment_task_spot``) as related,
so an agent working on the page's own work takes what lands on the page as its
next step even though the page's task sits beside that work, not under it.

Nothing here writes.
"""

from __future__ import annotations

_CHAIN = """
    WITH RECURSIVE up(id,parent_id,plan_id) AS (
        SELECT id,parent_id,plan_id FROM plan_nodes WHERE id=?
        UNION ALL SELECT n.id,n.parent_id,n.plan_id FROM plan_nodes n JOIN up ON n.id=up.parent_id
    ) SELECT id,parent_id,plan_id FROM up
"""


def _chain(db, node_id: str) -> list:
    """The node and its ancestors, nearest first; empty when the node does not exist."""
    return db.execute(_CHAIN, (node_id,)).fetchall()


def top_level(db, node_id: str) -> str | None:
    """The top-level item ``node_id`` sits under (itself when it is one), or None when it does not exist."""
    chain = _chain(db, node_id)
    return str(chain[-1]["id"]) if chain else None


def _linked(db, ours: list[str], theirs: list[str]) -> bool:
    marks_ours, marks_theirs = ",".join("?" for _ in ours), ",".join("?" for _ in theirs)
    return db.execute(
        f"""SELECT 1 FROM plan_node_dependencies
            WHERE (node_id IN ({marks_ours}) AND depends_on_node_id IN ({marks_theirs}))
               OR (node_id IN ({marks_theirs}) AND depends_on_node_id IN ({marks_ours}))
            LIMIT 1""",
        (*ours, *theirs, *theirs, *ours),
    ).fetchone() is not None


def related(db, node_id: str, other_id: str) -> bool:
    """Whether two tasks share a top-level item in one plan, or a dependency links their branches.

    Each branch is the task's live chain (``plans.aggregates.ancestors``): it stops below an archived
    ancestor, so an archived item relates nothing under it.
    """
    from plans.aggregates import ancestors

    ours, theirs = ancestors(db, node_id), ancestors(db, other_id)
    if not ours or not theirs:
        return False
    if ours[-1]["plan_id"] == theirs[-1]["plan_id"] and ours[-1]["id"] == theirs[-1]["id"]:
        return True
    return _linked(db, [str(row["id"]) for row in ours], [str(row["id"]) for row in theirs])


def to_page_task(db, node_id: str, page_task_id: str) -> bool:
    """Whether ``node_id`` is the page's task, related to it, or related to the task that owns the page."""
    if node_id == page_task_id or related(db, node_id, page_task_id):
        return True
    owner = _page_owner(db, page_task_id)
    return owner is not None and related(db, node_id, owner)


def _page_owner(db, page_task_id: str) -> str | None:
    """The task the page belongs to in the page task's plan, climbed out of workflow runs as placement does."""
    from plans import comment_task_spot

    row = db.execute(
        "SELECT n.plan_id, l.artifact_id FROM plan_nodes n JOIN plan_node_artifact_links l ON l.node_id=n.id "
        "WHERE n.id=? AND l.role='input' ORDER BY l.created_at LIMIT 1",
        (page_task_id,),
    ).fetchone()
    if row is None:
        return None
    owner = comment_task_spot.owner_outside_runs(db, str(row["plan_id"]), str(row["artifact_id"]))
    return None if owner is None or str(owner["id"]) == page_task_id else str(owner["id"])
