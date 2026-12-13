"""The one worker-owned step a hand-over seeds in the worker's own plan.

A delegated worker answers through its own plan: its verdict is a
``request_review`` on a task of its own, and its model cost binds to that task's
attempt. The first hand-over of a review step therefore seeds one worker-owned
task -- by the one mechanism the rejection path seeds its ``Revise:`` step with.
Exactly one open worker step per hand-over: a worker whose plan already holds an
open step for the handed step is not seeded again.
"""

from __future__ import annotations

import plans.service as service

#: The states a worker step is open in; a settled one never blocks a new seed.
_OPEN_STATES = ("pending", "active", "review_requested")


def seed_worker_hand_over(
    connection, *, worker: str, node_id: str, title: str,
    acceptance_criteria: str, description: str | None,
    actor_id: str | None, provenance: str,
) -> str | None:
    """One open worker-owned step for a hand-over of ``node_id``; None if it holds one.

    The step's ``intent_node_id`` is the handed step's canonical intent -- the
    plan's one tie between a worker's task and the step it answers. A rejection
    seeds its ``Revise:`` step before attaching, and a re-attach finds the step
    it already seeded: both land here, and both seed nothing beside what is open.
    """
    from plans import intent_creation

    intent = intent_creation.canonical(connection, node_id)["id"]
    worker_plan = service.ensure_plan("thread", worker, db=connection)
    marks = ",".join("?" for _ in _OPEN_STATES)
    held = connection.execute(
        f"""SELECT 1 FROM plan_nodes WHERE plan_id=? AND intent_node_id=?
              AND archived_at IS NULL AND state IN ({marks}) LIMIT 1""",
        (worker_plan.id, intent, *_OPEN_STATES),
    ).fetchone()
    if held is not None:
        return None
    step = service.add_node(
        worker_plan.id, kind="task", title=title,
        acceptance_criteria=acceptance_criteria,
        description=description, intent_node_id=intent,
        actor_id=actor_id, provenance=provenance, db=connection,
    )
    return step.id


def seed_review_hand_over(connection, node, worker: str, *, actor_id: str | None, provenance: str) -> None:
    """Seed the reviewer's own step when ``node`` is a review step; nothing else.

    The review step is the same predicate that tells a reviewer to hand in a
    verdict (``review_settle.review_step``): the step its creation payload marks
    ``workflow_by: reviewer``. The seeded task's description is the reviewer's
    brief, bounded as a revision's feedback is, so the worker reads from its own
    plan what it judges against.
    """
    from plans import review_settle, workflow_fields
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES, bounded

    if not review_settle.review_step(workflow_fields.creation_payload(connection, str(node["id"]))):
        return
    from plans.delegate_attach import _reviewer_brief

    brief = _reviewer_brief(connection, node)
    seed_worker_hand_over(
        connection, worker=worker, node_id=str(node["id"]),
        title=f"Review: {node['title']}",
        acceptance_criteria=str(node["acceptance_criteria"]),
        description=bounded(brief, REVISION_BRIEF_MAX_BYTES) if brief is not None else None,
        actor_id=actor_id, provenance=provenance,
    )