"""Resuming restarts an agent whose only work is judging a worker's return (#5168).

A step whose worker is paused reads "Its worker is paused", which is not work
its owner can do. So what an agent can do after a resume is only known once
every plan the resume brings back is running again.
"""

from __future__ import annotations

import pytest

from automation import plan_liveness, plan_liveness_terminal
from automation.turn_end_effects import PendingTurnEndEffects
from core import stop_causes
from infra.thread_driver import finish_turn
from infra.thread_recovery import RESTART_TURN_ERROR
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


def _parent_turn_ends(db, turn_id: str, outcome: str = "completed", error: str | None = None) -> None:
    """The parent has a Turn that ends now, through the code that ends a real one."""
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch)"
        " VALUES (?,'parent',0,'native/model','running','2026-08-01T00:00:00','boot-1')",
        (turn_id,),
    )
    if outcome == "cancelled":  # A person's Stop marks the Turn before it ends.
        stop_causes.mark_user_stop(turn_id)
    finish_turn(
        turn_id, outcome=outcome, error=error, ended_at="2026-08-01T00:01:00",
        successor_turn_id=f"after-{turn_id}", boot_epoch="boot-1", db=db,
    )
    stop_causes.clear_user_stop(turn_id)
    if outcome != "cancelled":  # A stopped Turn never reaches the plan's own turn end.
        plan_liveness_terminal.on_thread_turn_complete(
            "parent", outcome=outcome, error=error, turn_id=turn_id, db=db,
            effects=PendingTurnEndEffects(),
        )
    db.commit()


def test_resuming_only_the_worker_gives_its_lead_the_wake_back(db):
    """The lead's Turn ended while its worker was paused, so its wake was dropped (#5218)."""
    _return_to_judge(db)
    _change(db, "worker", "pause")
    _parent_turn_ends(db, "during-pause")
    assert _wake(db, "parent") == "cancelled"

    _change(db, "worker", "resume")

    assert _wake(db, "parent") == "armed"
    assert _queued(db, "parent") == []


@pytest.mark.parametrize(("outcome", "error"), [("cancelled", None), ("error", "model exploded")])
def test_resuming_only_the_worker_leaves_a_stopped_or_failed_lead_idle(db, outcome, error):
    """A Stop, or a failure that is not retried, outlasts the resume; the lead's next Turn ends it."""
    _return_to_judge(db)
    _change(db, "worker", "pause")
    _parent_turn_ends(db, "ended-early", outcome, error)

    _change(db, "worker", "resume")
    assert _wake(db, "parent") == "cancelled"
    assert _queued(db, "parent") == []

    _change(db, "worker", "pause")
    _parent_turn_ends(db, "written-to-again")
    _change(db, "worker", "resume")
    assert _wake(db, "parent") == "armed"


def test_resuming_only_the_worker_wakes_a_lead_whose_turn_a_restart_ended(db):
    """A restart keeps its recovery, so its error does not end the lead's reminders."""
    _return_to_judge(db)
    _change(db, "worker", "pause")
    _parent_turn_ends(db, "restarted", "error", RESTART_TURN_ERROR)

    _change(db, "worker", "resume")

    assert _wake(db, "parent") == "armed"


def test_resuming_a_worker_leaves_a_paused_lead_without_a_wake(db):
    """The lead's own pause still holds it; its own resume decides its wake."""
    _return_to_judge(db)
    _change(db, "parent", "pause")

    _change(db, "worker", "resume")
    assert _wake(db, "parent") == "cancelled"

    _change(db, "parent", "resume")
    assert _wake(db, "parent") == "armed"


def _return_during_a_pause(
    db, paused: str, ended: str = "mark_done", *, own_task: bool = False, worker_resumed: bool = False,
):
    """A worker settles its only step in a Turn that ends once the pause has begun."""
    said = {"evidence": "Checked"} if ended == "mark_done" else {}
    service.ensure_plan("thread", "grandparent", db=db)
    step, plan, node = delegated(db)
    own = None
    if own_task:
        parent_plan = service.get_node(step.id, db=db).plan_id
        own = service.add_node(
            parent_plan, kind="task", title="Own work", acceptance_criteria="Done", db=db,
        )
        service.transition_node(own.id, "active", db=db)
    service.transition_node(node.id, "active", actor_id="worker", db=db)
    begin_worker_turn(db)
    boundary.mutate(
        plan.id, ended,
        {"node_id": node.id, "expected_revision": service.get_node(node.id, db=db).revision, **said},
        actor=worker_actor(), provenance="tool.plans", mutation_id="end-1", db=db,
    )
    _change(db, paused, "pause")
    if worker_resumed:
        _change(db, "worker", "resume")
    # The running Turn takes the pause's notice before it ends; left queued, the worker would read as at work.
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE delivery_state='queued'")
    db.execute("UPDATE active_turns SET status='completed' WHERE thread_id='worker'")
    end_worker_turn(db)
    db.commit()
    assert service.get_node(step.id, db=db).state == "active"
    assert _queued(db, "parent") == []
    return step, own


@pytest.mark.parametrize("paused", ["parent", "grandparent"])
@pytest.mark.parametrize("ended", ["mark_done", "fail"])
@pytest.mark.parametrize("worker_resumed", [False, True])
def test_a_return_that_landed_during_the_pause_is_told_at_the_resume(db, paused, ended, worker_resumed):
    """The resume hands the return over; it never calls the finished step the agent's work.

    So too when the worker had been resumed on its own, which this resume doesn't bring back.
    """
    step, _own = _return_during_a_pause(db, paused, ended, worker_resumed=worker_resumed)

    _change(db, paused, "resume")

    assert service.get_node(step.id, db=db).state == "review_requested"
    assert _queued(db, "parent") == ["child_returned"]
    assert delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[]) == []
    assert _queued(db, "parent") == ["child_returned"]


@pytest.mark.parametrize("paused", ["parent", "grandparent"])
def test_a_return_does_not_take_the_place_of_the_agents_own_task(db, paused):
    """The finished step comes first in plan order, but the agent's own task is what starts."""
    step, own = _return_during_a_pause(db, paused, own_task=True)

    _change(db, paused, "resume")

    assert admission.project(step.id, db=db)["selection"] is None
    assert admission.project(own.id, db=db)["selection"] is not None
    assert sorted(_queued(db, "parent")) == ["child_returned", "work_selected"]


def test_a_resume_selects_a_step_whose_worker_has_nothing_left_on_it(db):
    """The step is its owner's own work again, so the resume picks it as before the pause."""
    service.ensure_plan("thread", "grandparent", db=db)
    step, plan, _node = delegated(db, with_worker_node=False)
    parent_plan = service.get_node(step.id, db=db).plan_id
    # The agent's own write selects the step, so it hasn't been told before the resume.
    admission.reconcile_plan(
        parent_plan, actor_id="parent", provenance="test", causing_executor="parent", db=db,
    )
    assert admission.project(step.id, db=db)["selection"] is not None
    assert _queued(db, "parent") == []

    _change(db, "parent", "pause")
    assert admission.project(step.id, db=db)["selection"] is None
    _change(db, "parent", "resume")

    assert service.ensure_plan("thread", "worker", db=db).id == plan.id
    assert admission.project(step.id, db=db)["selection"] is not None
    # The resume tells it, like any task of its own that a resume selects, and arms its wake.
    assert _queued(db, "parent") == ["work_selected"]
    assert _wake(db, "parent") == "armed"
