"""A worker stops inside a pause while one of its steps is with a helper of its own (#5025).

Whether it waits on that helper is decided as it is with nothing paused. Each case is
also stopped just before the pause, so the pause can't change what the parent is told.
"""

from __future__ import annotations

import pytest

from automation import plan_liveness
from plans import delegation, holds, later_fields, mutations, service
from tests.child_parent_notice_helpers import begin_worker_turn, delegated, seeded_db, wakes
from tests.plan_execution_helpers import agent_watch
from tests.test_paused_agent_news import _change, _worker_news


def _hand_to(db, plan, thread: str, *, spawned_by: str, finished_before: bool = False):
    """Give a step of ``plan`` to a helper that has one step of its own; return both and its plan.

    The helper's step is open, or was settled before the hand-over (``finished_before``).
    """
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at)"
        " VALUES (?,'user-1','project-1',?,'native/model','t','t')", (thread, spawned_by))
    handed = service.add_node(plan.id, kind="task", title=thread, acceptance_criteria="Done", db=db)
    helper_plan = service.ensure_plan("thread", thread, db=db)
    part = service.add_node(helper_plan.id, kind="task", title="Part", acceptance_criteria="Done", db=db)
    if finished_before:
        mutations.fail_node(part.id, actor_id=thread, db=db)
    mutations.attach_spawned_thread(handed.id, thread, db=db)
    return handed, helper_plan, part


def _set_aside(db, node, thread: str) -> None:
    later_fields.flip(db, node.id, later=True, reason="Not now", actor_id=thread, provenance="test")


def _working(db, thread: str) -> None:
    """Between Turns with work to do: the state a pause stops and a resume restores."""
    plan_liveness.on_turn_complete(thread, db=db)
    assert plan_liveness.wake_for(thread, db)["status"] == plan_liveness.ARMED


def _left_to_the_user(db, node, how: str) -> None:
    """Make a helper's step one that only the user can move on."""
    revision = service._node_row(db, node.id)["revision"]
    if how == "assigned_to_the_user":
        db.execute("UPDATE plan_nodes SET assignee='user' WHERE id=?", (node.id,))
    elif how == "paused_by_the_user":
        holds.pause(node.id, "Not yet", expected_revision=revision, actor_id="user:user-1",
                    provenance="test", db=db)
    else:
        holds.block(node.id, reason_key="needs_user", reason="Needs you", owner_kind="user", owner_id=None,
                    expected_revision=revision, actor_id="helper", provenance="test", db=db)


def _told(db) -> int:
    """How many times the parent was told that its worker stopped."""
    return len([row for row in wakes(db) if ":child_stopped_open:" in str(row["id"])])


@pytest.mark.parametrize("order", ["stopped_before_the_pause", "stopped_during_it"])
@pytest.mark.parametrize(("helper", "told"), [
    ("working", 0),
    ("working_on_a_step_set_aside", 0),
    ("waiting_on_a_working_helper_it_set_aside", 0),
    ("waiting_for_a_date", 0),
    ("not_working", 0),
    ("paused_on_its_own", 1),
])
def test_the_pause_does_not_change_whether_the_parent_hears_of_the_stop(helper, told, order) -> None:
    db = seeded_db()
    _step, plan, node = delegated(db)
    handed, helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker")
    if helper == "waiting_on_a_working_helper_it_set_aside":
        mutations.fail_node(part.id, actor_id="helper", db=db)
        second, _plan, _part = _hand_to(db, helper_plan, "second", spawned_by="helper")
        _working(db, "second")
        _set_aside(db, second, "helper")
    elif helper == "waiting_for_a_date":
        agent_watch(db, part.id)
    elif helper != "not_working":
        _working(db, "helper")
    if helper == "working_on_a_step_set_aside":
        _set_aside(db, handed, "worker")
    begin_worker_turn(db)
    db.commit()
    if helper == "paused_on_its_own":
        _change(db, "helper", "pause")

    if order == "stopped_during_it":
        _change(db, "parent", "pause")
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert _told(db) == told


@pytest.mark.parametrize("order", ["stopped_before_the_pause", "stopped_during_it"])
@pytest.mark.parametrize(("left", "also", "told"), [
    ("assigned_to_the_user", None, 1),
    ("paused_by_the_user", None, 1),
    ("blocked_on_the_user", None, 1),
    ("blocked_on_the_user", "a_step_of_its_own", 0),
    ("blocked_on_the_user", "a_message_waiting", 0),
])
def test_a_helper_left_with_only_the_users_work_is_not_waited_on(left, also, told, order) -> None:
    """With nothing else to do, neither goes on after the resume, so the parent hears of the stop."""
    db = seeded_db()
    _step, plan, node = delegated(db)
    _handed, helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker")
    _left_to_the_user(db, part, left)
    if also == "a_step_of_its_own":
        service.add_node(helper_plan.id, kind="task", title="Other", acceptance_criteria="Done", db=db)
    elif also == "a_message_waiting":
        db.execute("INSERT INTO messages (id,thread_id,role,content,created_at,input_order,delivery_state)"
                   " VALUES ('m1','helper','user','Go on','t',1,'queued')")
    begin_worker_turn(db)
    db.commit()

    if order == "stopped_during_it":
        _change(db, "parent", "pause")
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert _told(db) == told


@pytest.mark.parametrize("finished", ["before_the_pause", "during_it"])
def test_a_finished_helpers_return_restarts_the_worker_so_the_parent_is_not_told(finished) -> None:
    """The return waits out the pause. The resume takes it and wakes the worker, once."""
    db = seeded_db()
    _step, plan, node = delegated(db)
    handed, _helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker")
    if finished == "before_the_pause":
        mutations.fail_node(part.id, actor_id="helper", db=db)
    begin_worker_turn(db)
    db.commit()
    _change(db, "parent", "pause")
    if finished == "during_it":
        mutations.fail_node(part.id, actor_id="helper", db=db)
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert _told(db) == 0
    assert delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[]) == []
    _change(db, "parent", "resume")
    assert service.get_node(handed.id, db=db).state == "review_requested"
    assert delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[]) == []
    returned = [row for row in wakes(db, "worker") if ":child_returned:" in str(row["id"])]
    assert [row["delivery_state"] for row in returned] == ["queued"]


@pytest.mark.parametrize("order", ["stopped_before_the_pause", "stopped_during_it"])
def test_a_helper_whose_return_was_already_taken_is_not_waited_on(order) -> None:
    """The harvest takes a return once, so nothing restarts the worker and the parent hears of the stop."""
    db = seeded_db()
    _step, plan, node = delegated(db)
    handed, _helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker")
    mutations.fail_node(part.id, actor_id="helper", db=db)
    delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[])
    assert service.get_node(handed.id, db=db).state == "review_requested"
    # The worker has read the return and put off its verdict.
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id='worker'")
    _set_aside(db, handed, "worker")
    begin_worker_turn(db)
    db.commit()

    if order == "stopped_during_it":
        _change(db, "parent", "pause")
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert _told(db) == 1
    if order == "stopped_during_it":
        _change(db, "parent", "resume")
    assert delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[]) == []


@pytest.mark.parametrize("order", ["stopped_before_the_pause", "stopped_during_it"])
@pytest.mark.parametrize("handed_is", ["ready", "set_aside"])
@pytest.mark.parametrize("finished", ["before_it_was_given_the_step", "before_the_step_was_restated"])
def test_a_helper_that_finished_only_older_work_is_not_waited_on(finished, handed_is, order) -> None:
    """No return is taken from it after the resume, so the parent hears of the stop (#5323)."""
    db = seeded_db()
    _step, plan, node = delegated(db)
    reused = finished == "before_it_was_given_the_step"
    handed, _helper_plan, part = _hand_to(db, plan, "helper", spawned_by="worker", finished_before=reused)
    if not reused:
        mutations.fail_node(part.id, actor_id="helper", db=db)
        mutations.edit_node(handed.id, acceptance_criteria="Done, with a chart", actor_id="worker", db=db)
        # It has read the new criteria and added no step for them.
        db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id='helper'")
    if handed_is == "set_aside":
        _set_aside(db, handed, "worker")
    begin_worker_turn(db)
    db.commit()

    if order == "stopped_during_it":
        _change(db, "parent", "pause")
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert _told(db) == 1
    if order == "stopped_during_it":
        _change(db, "parent", "resume")
    assert delegation.harvest_ready_children(db=db, drives=[], changed_plan_ids=[]) == []
    assert service.get_node(handed.id, db=db).state == "pending"
    assert not [row for row in wakes(db, "worker") if ":child_returned:" in str(row["id"])]
