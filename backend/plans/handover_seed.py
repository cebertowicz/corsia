"""The worker-owned step a hand-over seeds in the worker's own plan.

A delegated worker answers through its own plan: its verdict is a
``request_review`` on a task of its own, and its model cost binds to that
task's attempt. The first hand-over of a review step therefore seeds one
worker-owned task, and both seeding paths share one creation.

They differ in the guard. ``seed_worker_hand_over`` seeds only when the
worker's plan holds no open step for the handed step -- the attach path's
idempotency, so a re-attach adds no second open step. A review handed over
again after its check script gave no result does get a new one:
``close_unsettled_return`` closes the returned step first.
``create_worker_step`` creates unconditionally -- the rejection path's, whose
``Revise:`` step must exist for every reject. The guard cannot gate that path:
it keys on the handed step's canonical intent, a key wider than one hand-over.
"""

from __future__ import annotations

import plans.service as service

#: The states a worker step is open in; a settled one never blocks a new seed.
_OPEN_STATES = ("pending", "active", "review_requested")


def create_worker_step(
    connection, *, worker: str, node_id: str, title: str,
    acceptance_criteria: str, description: str | None,
    actor_id: str | None, provenance: str,
) -> str:
    """The worker's own step for a hand-over of ``node_id``, created
    unconditionally.

    The step's ``intent_node_id`` is the handed step's canonical intent -- the
    plan's one tie between a worker's task and the step it answers.
    """
    from plans import intent_creation

    intent = intent_creation.canonical(connection, node_id)["id"]
    worker_plan = service.ensure_plan("thread", worker, db=connection)
    step = service.add_node(
        worker_plan.id, kind="task", title=title,
        acceptance_criteria=acceptance_criteria,
        description=description, intent_node_id=intent,
        actor_id=actor_id, provenance=provenance, db=connection,
    )
    return step.id


def seed_worker_hand_over(
    connection, *, worker: str, node_id: str, title: str,
    acceptance_criteria: str, description: str | None,
    actor_id: str | None, provenance: str,
) -> str | None:
    """One open worker step for a hand-over of ``node_id``; None if it holds one.

    The guard asks whether the worker's plan already holds an open step whose
    ``intent_node_id`` is the handed step's canonical intent. That key is wider
    than one hand-over -- every task a worker adds in its own plan inherits it,
    and a revision and sibling workflow steps share it -- so this guards only
    the attach path's idempotency. The rejection path creates instead of seeds
    (``create_worker_step``): a reject must seed its ``Revise:`` step even when
    the worker holds other open steps.
    """
    from plans import intent_creation, node_states

    intent = intent_creation.canonical(connection, node_id)["id"]
    worker_plan = service.ensure_plan("thread", worker, db=connection)
    marks = ",".join("?" for _ in _OPEN_STATES)
    held = connection.execute(
        f"""SELECT 1 FROM plan_nodes n WHERE n.plan_id=? AND n.intent_node_id=?
              AND {node_states.in_work_sql('n')}
              AND {node_states.outside_retired_branch_sql('n')}
              AND n.state IN ({marks}) LIMIT 1""",
        (worker_plan.id, intent, *_OPEN_STATES),
    ).fetchone()
    if held is not None:
        return None
    return create_worker_step(
        connection, worker=worker, node_id=node_id, title=title,
        acceptance_criteria=acceptance_criteria, description=description,
        actor_id=actor_id, provenance=provenance,
    )


#: The close reason of a reviewer's returned step when its review is handed over again.
HANDED_OVER_AGAIN = "Handed over again: the check script did not settle this return"


def close_unsettled_return(connection, node, *, actor_id: str | None, provenance: str) -> None:
    """Close the reviewer's steps behind a return its check script left unsettled.

    Handing the review over again seeds the reviewer a new step, and that step's verdict
    alone is the new return: left in review, the old one would hold back the seed and
    its verdict would be read together with the new one.
    """
    from plans import closure, delegation_harvest

    for leaf in delegation_harvest.returned_steps(connection, node):
        closure.close_node(
            str(leaf["id"]), reason=HANDED_OVER_AGAIN, actor_id=actor_id, provenance=provenance, db=connection,
        )


def seed_review_hand_over(connection, node, worker: str, *, actor_id: str | None, provenance: str) -> None:
    """Seed the reviewer's own step when ``node`` is a review step; nothing else.

    The review step is the same predicate that tells a reviewer to hand in a
    verdict (``review_settle.review_step``): the step its creation payload marks
    ``workflow_by: reviewer``. The seeded task's description is the reviewer's
    brief, bounded as a revision's feedback is, so the worker reads from its own
    plan what it judges against. What was asked is sent whole only while the brief
    fits that bound with it, so it never costs the brief its step's check.
    """
    from plans import review_settle, workflow_fields
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES, bounded, json_bytes

    if not review_settle.review_step(workflow_fields.creation_payload(connection, str(node["id"]))):
        return
    from plans.delegate_attach import _reviewer_brief

    brief = _reviewer_brief(connection, node, worker=worker)
    if brief is not None and json_bytes(brief) > REVISION_BRIEF_MAX_BYTES:
        brief = _reviewer_brief(connection, node, worker=worker, asked_max_bytes=0)
    seed_worker_hand_over(
        connection, worker=worker, node_id=str(node["id"]),
        title=f"Review: {node['title']}",
        acceptance_criteria=str(node["acceptance_criteria"]),
        description=bounded(brief, REVISION_BRIEF_MAX_BYTES) if brief is not None else None,
        actor_id=actor_id, provenance=provenance,
    )
