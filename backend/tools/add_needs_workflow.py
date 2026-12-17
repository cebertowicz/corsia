"""Work of an hour or more says how it will run and what it hands over, in the call that adds it.

An agent's add or insert of a task sized M or larger (or sized unknown) outside any workflow
run is refused until it names its workflow (a run, or ``workflow_ref``) or carries
``no_workflow_reason`` (why no workflow fits), and until it names its ``deliverable``. A run
(a phase with ``workflow_ref``) is asked for its deliverable only when it carries such a size;
phases need no size, so an unsized run is not asked. Nothing
is held: adding it again with the fields goes through, and the plans boundary keeps them on
the node_created event.

Not asked: split, follow-ups and corrections (other operations), tasks the platform or the
person makes (they don't come through this tool), and a temporary worker's tasks (its
parent's run or reason already covers the step it works on). That read is a live
structured attachment, so a persistent agent attached to another plan's task is also not
asked while it stays attached.
"""

from __future__ import annotations

from typing import Any

from plans.public import PlanInputError, has_open_structured_attachment
from tools.workflow_run_parent import plan_reachable

#: Under an hour on the shipped size scale (XS under 15 min, S under 1 h). Basis: the
#: approved requirement covers work of "an hour or more".
_UNDER_AN_HOUR = frozenset({"XS", "S"})

TASK_REFUSAL = (
    "This task is an hour or more of work (or is sized unknown), so say how it will run. "
    "To run it under a workflow, add a run instead: a phase with `workflow_ref` (the "
    "workflow's skill name) under the plain phase that holds this work; `general-work` fits "
    "any one-off. If no workflow fits, add it again with `no_workflow_reason`: why not. "
    "Workflows you have: {names}."
)
DELIVERABLE_TOO = " Name its `deliverable` too: what it hands over when it's done."
DELIVERABLE_REFUSAL = (
    "This {kind} is an hour or more of work (or is sized unknown), so name what it hands "
    "over: add it again with `deliverable`."
)


def validate(operation: str, params: dict[str, Any], db, plan_id: str, actor, names) -> None:
    """Refuse an agent's add or insert of hour-plus work that doesn't say how it runs.

    Naming a workflow (``workflow_ref``, on a run or on a task) answers how it runs, so only
    the deliverable is asked. Anything under a run is not asked: its run already answered.
    """

    if operation not in {"add", "insert"}:
        return
    kind = params.get("kind", "task")
    named = isinstance(params.get("workflow_ref"), str)
    if kind != "task" and not (kind == "phase" and named):
        return
    size = params.get("size")
    if not isinstance(size, str) or size in _UNDER_AN_HOUR:
        # A task with no size is refused by the plans boundary itself.
        return
    missing_reason = not named and params.get("no_workflow_reason") is None
    missing_deliverable = params.get("deliverable") is None
    if not (missing_reason or missing_deliverable):
        return
    if _temporary_worker(db, actor) or _inside_run(params, db, plan_id, actor):
        return
    if missing_reason:
        listed = ", ".join(sorted(names)) or "none"
        raise PlanInputError(
            TASK_REFUSAL.format(names=listed) + (DELIVERABLE_TOO if missing_deliverable else "")
        )
    raise PlanInputError(DELIVERABLE_REFUSAL.format(kind="run" if kind == "phase" else "task"))


def _temporary_worker(db, actor) -> bool:
    """Whether the caller is a worker its parent's plan task delegated to."""

    thread_id = getattr(actor, "thread_id", None)
    return isinstance(thread_id, str) and has_open_structured_attachment(thread_id, db=db)


def _inside_run(params: dict[str, Any], db, plan_id: str, actor) -> bool:
    """Whether the new node sits under a workflow run, on a plan the caller may reach.

    An insert takes its parent from its ``before_node_id`` sibling. A parent that can't be
    read, or a plan the caller can't reach, is left to the mutation's own error, so it counts
    as inside (nothing refused here).
    """

    parent_id = params.get("parent_id")
    before = params.get("before_node_id")
    if parent_id is None and before is None:
        return False
    if not plan_reachable(db, plan_id, actor):
        return True
    if parent_id is None:
        sibling = db.execute(
            "SELECT parent_id FROM plan_nodes WHERE id=? AND plan_id=?", (before, plan_id),
        ).fetchone()
        if sibling is None:
            return True
        parent_id = sibling["parent_id"]
    seen: set[str] = set()
    while isinstance(parent_id, str) and parent_id not in seen:
        seen.add(parent_id)
        row = db.execute(
            "SELECT kind, workflow_ref, parent_id FROM plan_nodes WHERE id=? AND plan_id=?",
            (parent_id, plan_id),
        ).fetchone()
        if row is None:
            return True
        if row["kind"] == "phase" and row["workflow_ref"] is not None:
            return True
        parent_id = row["parent_id"]
    return False
