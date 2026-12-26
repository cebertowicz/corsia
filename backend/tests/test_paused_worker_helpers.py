"""A worker stops inside a pause while one of its steps is with a helper of its own (#5025).

The stop is news for its parent exactly when the resume starts none of them. Each case
resumes and looks, so what the parent is told can't drift from what the resume does.
"""

from __future__ import annotations

import pytest

from automation import plan_liveness
from plans import later_fields, mutations, service
from tests.child_parent_notice_helpers import begin_worker_turn, delegated, seeded_db, wakes
from tests.test_paused_agent_news import _change, _worker_news


def _hand_to(db, plan, thread: str, *, spawned_by: str):
    """Give a step of ``plan`` to a new helper that has one step of its own; return both and its plan."""
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at)"
        " VALUES (?,'user-1','project-1',?,'native/model','t','t')", (thread, spawned_by))
    handed = service.add_node(plan.id, kind="task", title=thread, acceptance_criteria="Done", db=db)
    helper_plan = service.ensure_plan("thread", thread, db=db)
    part = service.add_node(helper_plan.id, kind="task", title="Part", acceptance_criteria="Done", db=db)
    mutations.attach_spawned_thread(handed.id, thread, db=db)
    return handed, helper_plan, part


def _working(db, thread: str) -> None:
    """Between Turns with work to do: the state a pause stops and a resume restores."""
    plan_liveness.on_turn_complete(thread, db=db)
    assert plan_liveness.wake_for(thread, db)["status"] == plan_liveness.ARMED


@pytest.mark.parametrize(("helper", "restarts"), [
    ("working", True),
    ("working_on_a_step_set_aside", True),
    ("waiting_on_a_working_helper", True),
    ("not_working", False),
    ("finished_before_the_pause", False),
    ("finished_during_the_pause", False),
    ("paused_on_its_own", False),
])
def test_the_parent_hears_of_the_stop_unless_the_resume_restarts_a_helper(helper, restarts) -> None:
    db = seeded_db()
    _step, plan, node = delegated(db)
    handed, helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker")
    if helper == "waiting_on_a_working_helper":
        mutations.fail_node(part.id, actor_id="helper", db=db)
        _hand_to(db, helper_plan, "second", spawned_by="helper")
        _working(db, "second")
    elif helper == "finished_before_the_pause":
        mutations.fail_node(part.id, actor_id="helper", db=db)
    elif helper != "not_working":
        _working(db, "helper")
    if helper == "working_on_a_step_set_aside":
        later_fields.flip(db, handed.id, later=True, reason="Not now", actor_id="worker", provenance="test")
    begin_worker_turn(db)
    db.commit()
    if helper == "paused_on_its_own":
        _change(db, "helper", "pause")
    _change(db, "parent", "pause")
    if helper == "finished_during_the_pause":
        mutations.fail_node(part.id, actor_id="helper", db=db)

    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    told = [row for row in wakes(db) if ":child_stopped_open:" in str(row["id"])]
    _change(db, "parent", "resume")
    armed = [
        thread for thread in ("worker", "helper", "second")
        if (wake := plan_liveness.wake_for(thread, db)) and wake["status"] == plan_liveness.ARMED
    ]
    assert bool(armed) is restarts
    assert len(told) == (0 if restarts else 1)
