"""Resuming restarts an agent whose only work is judging a worker's return (#5168).

A step whose worker is paused reads "Its worker is paused", which is not work
its owner can do. So what an agent can do after a resume is only known once
every plan the resume brings back is running again.
"""

from __future__ import annotations

import pytest

from automation import plan_liveness
from plans import admission, boundary, delegation, service
from plans.boundary import PlanActor
from tests.child_parent_notice_helpers import (
    begin_worker_turn, db, delegated, end_worker_turn, wakes, worker_actor,
)

__all__ = ["db"]

USER = PlanActor(None, "user-1", "project-1", kind="user")


def _change(db, thread_id: str, operation: str) -> dict:
    """Pause or resume one agent's plan as the user."""
    plan = service.ensure_plan("thread", thread_id, db=db)
    return boundary.mutate(
        plan.id, operation, {"expected_revision": plan.revision},
        actor=USER, provenance="test.resume_judge",
        mutation_id=f"{operation}-{thread_id}-{plan.revision}", db=db,
    ).result


def _wake(db, thread_id: str) -> str | None:
    row = plan_liveness.wake_for(thread_id, db)
    return None if row is None else row["status"]


def _queued(db, thread_id: str) -> list[str]:
    """The kinds of plan wake waiting to start this agent, oldest first."""
    return [str(row["id"]).split(":")[1] for row in wakes(db, thread_id) if row["delivery_state"] == "queued"]


def _return_to_judge(db):
    """A worker whose only step ended, and a parent whose Turn left it unjudged."""
    service.ensure_plan("thread", "grandparent", db=db)
    step, _plan, node = delegated(db)
    service.transition_node(node.id, "active", actor_id="worker", db=db)
    service.transition_node(node.id, "failed", actor_id="worker", db=db)
    assert delegation.harvest_ready_children(
        db=db, drives=[], changed_plan_ids=[],
    ) == [step.id]
    assert service.get_node(step.id, db=db).state == "review_requested"
    db.execute(
        "UPDATE messages SET delivery_state='delivered' WHERE thread_id='parent'"
        " AND delivery_state='queued'"
    )
    plan_liveness.on_turn_complete("parent", db=db)
    db.commit()
    assert _wake(db, "parent") == "armed"
    assert _wake(db, "worker") != "armed"
    return step


@pytest.mark.parametrize("paused", ["parent", "grandparent"])
def test_a_resume_restarts_an_agent_with_a_return_to_judge(db, paused):
    _return_to_judge(db)

    _change(db, paused, "pause")
    assert _wake(db, "parent") == "cancelled"
    _change(db, paused, "resume")

    assert _wake(db, "parent") == "armed"
    # The worker returned its work and was sent nothing: it stays finished.
    assert _wake(db, "worker") != "armed"


@pytest.mark.parametrize("paused", ["parent", "grandparent"])
@pytest.mark.parametrize("ended,said", [("mark_done", {"evidence": "Checked"}), ("fail", {})])
def test_a_return_that_landed_during_the_pause_is_told_once(db, paused, ended, said):
    """The worker's own notice says it; the resume doesn't first call the step the agent's work."""
    service.ensure_plan("thread", "grandparent", db=db)
    step, plan, node = delegated(db)
    service.transition_node(node.id, "active", actor_id="worker", db=db)
    begin_worker_turn(db)
    boundary.mutate(
        plan.id, ended,
        {"node_id": node.id, "expected_revision": service.get_node(node.id, db=db).revision, **said},
        actor=worker_actor(), provenance="tool.plans", mutation_id="end-1", db=db,
    )
    _change(db, paused, "pause")
    # The running Turn takes the pause's notice before it ends; left queued, the worker would read as at work.
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE delivery_state='queued'")
    db.execute("UPDATE active_turns SET status='completed' WHERE thread_id='worker'")
    end_worker_turn(db)
    db.commit()
    assert service.get_node(step.id, db=db).state == "active"
    _change(db, paused, "resume")
    assert _queued(db, "parent") == []

    assert delegation.harvest_ready_children(
        db=db, drives=[], changed_plan_ids=[],
    ) == [step.id]
    assert _queued(db, "parent") == ["child_returned"]


def test_a_resume_selects_a_step_whose_worker_has_nothing_left_on_it(db):
    """The step is its owner's own work again, so the resume picks it as before the pause."""
    service.ensure_plan("thread", "grandparent", db=db)
    step, plan, _node = delegated(db, with_worker_node=False)
    parent_plan = service.get_node(step.id, db=db).plan_id
    admission.reconcile_plan(parent_plan, actor_id="parent", provenance="test", db=db)
    assert admission.project(step.id, db=db)["selection"] is not None

    _change(db, "parent", "pause")
    assert admission.project(step.id, db=db)["selection"] is None
    _change(db, "parent", "resume")

    assert service.ensure_plan("thread", "worker", db=db).id == plan.id
    assert admission.project(step.id, db=db)["selection"] is not None
    # Told once, like any task of its own that a resume selects, and its wake is armed.
    assert _queued(db, "parent") == ["work_selected"]
    assert _wake(db, "parent") == "armed"
