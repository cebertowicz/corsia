"""An agent that ends the stop on its own task reads what was asked in that same reply, as from a start.

The agent is told of its own write by the reply alone, so an edit made while the task was
stopped is in front of it there or nowhere. Every call goes through the plan boundary.
"""

from __future__ import annotations

import json

import pytest

from plans import handoff_brief, holds, service
from tests.asked_helpers import DONE, GOAL, PUBLIC, STEPS, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, act, handed_task, wakes
from tests.test_asked_back_in_hand import _boom, whole_block
from tests.test_asked_change_notice import NEW_GOAL, edit
from tests.test_asked_missed_edits import hold

__all__ = ["db"]

FAR = {"type": "deadline", "value": "2099-01-01T00:00:00+00:00"}
NEW_DONE = "A monthly estimate with the working shown."
STOPS = ["blocker", "pause", "schedule", "event", "outside", "prerequisite"]


def call(db, operation: str, node_id: str, *, who: str = AUTHOR, **params) -> dict:
    result = act(db, service.get_node(node_id, db=db).plan_id, operation, node_id, as_thread=who, **params)
    assert isinstance(result, dict), result
    db.commit()
    return result


def paused(db, node_id: str, who: str = AUTHOR) -> str:
    """A pause an agent placed before agents lost pause; the hold's id."""
    holds.pause(
        node_id, "Later today", expected_revision=service.get_node(node_id, db=db).revision,
        actor_id=who, provenance="test", db=db,
    )
    db.commit()
    return holds.active_holds(node_id, db=db)[0]["id"]


def stop(db, how: str, node_id: str, who: str = AUTHOR):
    """Stop the task as ``how`` says; the agent's own call that ends the stop."""
    if how == "blocker":
        hold(db, node_id)
        hold_id = holds.active_holds(node_id, db=db)[-1]["id"]
        return lambda: call(db, "resolve_blocker", node_id, who=who, hold_id=hold_id)
    if how == "pause":
        hold_id = paused(db, node_id, who)
        return lambda: call(db, "resume_node", node_id, who=who, hold_id=hold_id)
    if how == "prerequisite":
        first = task(db, owner=who, title="Prerequisite")
        call(db, "add_dependency", node_id, who=who, depends_on_node_id=first)
        return lambda: call(db, "remove_dependency", node_id, who=who, depends_on_node_id=first)
    if how == "outside":
        armed = call(
            db, "block_node", node_id, who=who, owner_kind="external", reason_key="supplier", reason="Prices",
        )
    else:
        end = {"reason": "After lunch"} if how == "schedule" else {"expected_event": "till.counted"}
        armed = call(db, "arm_watch", node_id, who=who, condition=FAR, **end)
    return lambda: call(db, "resolve_watch", node_id, who=who, watch_id=armed["watch"]["id"])


def held_step(db, steps=STEPS):
    """The piece, its run and the run's first step in the author's slot, with the start's reply."""
    whole = piece(db)
    phase, found = run(db, parent=whole, steps=steps)
    return whole, phase, found["Estimate"], call(db, "start", found["Estimate"])


def holder(reply: dict) -> str | None:
    selection = reply["admission"]["selection"]
    return None if selection is None else selection["executor_thread_id"]


# The agent's own call


@pytest.mark.parametrize("edited", [True, False])
@pytest.mark.parametrize("how", STOPS)
def test_ending_its_own_stop_brings_what_a_start_brings(db, how, edited):
    whole, phase, step, started = held_step(db)
    resume = stop(db, how, step)
    expected = whole_block(whole, phase)
    if edited:
        edit(db, whole.id, actor="user:user-1", intent=NEW_GOAL, acceptance_criteria=NEW_DONE)
        expected |= {"requirements_revision": 2, "intent": NEW_GOAL, "acceptance_criteria": NEW_DONE}

    reply = resume()

    assert holder(reply) == AUTHOR
    assert reply.get("asked") == expected
    assert reply["step_hint"] == started["step_hint"]


def test_moving_its_own_task_out_of_a_waiting_branch_brings_the_piece(db):
    whole, phase, step, _started = held_step(db)
    attach(db, step, "helper")
    plan = service.ensure_plan("thread", "helper", db=db)
    waiting, free = (
        service.add_node(plan.id, kind="phase", title=title, acceptance_criteria="Done", db=db).id
        for title in ("Waiting", "Free")
    )
    own = task(db, owner="helper", parent_id=waiting)
    call(db, "start", own, who="helper")
    first = task(db, owner="helper", title="Prerequisite")
    call(db, "add_dependency", waiting, who="helper", depends_on_node_id=first)
    edit(db, whole.id, intent=NEW_GOAL)

    reply = call(db, "edit", own, who="helper", parent_id=free)

    assert holder(reply) == "helper"
    assert reply.get("asked") == whole_block(whole, phase) | {"requirements_revision": 2, "intent": NEW_GOAL}


def test_the_owner_of_a_step_its_helper_has_reads_what_a_start_brings(db):
    """The step is in its owner's slot while a helper works on it, so its owner is the one it returns to."""
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    started = call(db, "start", steps["Estimate"])
    resume = stop(db, "blocker", steps["Estimate"])

    reply = resume()

    assert holder(reply) == AUTHOR
    assert started["asked"] == whole_block(whole, phase)
    assert reply.get("asked") == started["asked"]


# A call that does not hand the task over


@pytest.mark.parametrize("how", ["blocker", "prerequisite"])
def test_only_the_last_of_two_stops_brings_it(db, how):
    _whole, _phase, step, _started = held_step(db)
    first, last = stop(db, how, step), stop(db, how, step)

    reply = first()
    assert holder(reply) is None and not {"asked", "step_hint"} & set(reply)

    reply = last()
    assert holder(reply) == AUTHOR and "asked" in reply


def test_nothing_comes_while_another_task_is_in_the_slot(db):
    _whole, _phase, step, _started = held_step(db)
    resume = stop(db, "blocker", step)
    other = task(db, title="Other work")
    call(db, "reorder", other, order_key=0)
    call(db, "start", other)

    reply = resume()

    assert holder(reply) is None
    assert set(reply) == {"admission", "node"}


def test_a_call_on_a_task_already_in_the_slot_brings_nothing(db):
    _whole, _phase, step, _started = held_step(db)

    for changes in ({"title": "Estimate it"}, {"acceptance_criteria": "The estimate adds up twice"}):
        reply = call(db, "edit", step, **changes)
        assert holder(reply) == AUTHOR
        assert not {"asked", "step_hint"} & set(reply)


def test_a_task_that_is_the_whole_piece_reads_as_its_start_does(db):
    own = task(db, intent=GOAL)
    started = call(db, "start", own)
    resume = stop(db, "blocker", own)

    reply = resume()

    assert set(reply) == set(started) == {"admission", "node"}
    assert reply["node"]["intent"] == GOAL


# Nobody else's reply changes


def test_the_persons_clear_answers_as_before_and_the_agent_is_told(db):
    whole, _phase, step, _started = held_step(db)
    hold_id = hold(db, step)
    edit(db, whole.id, actor="user:user-1", intent=NEW_GOAL)

    reply = act(db, whole.plan_id, "resolve_blocker", step, user=True, hold_id=hold_id)

    assert holder(reply) == AUTHOR
    assert set(reply) == {"admission", "node"}
    (content,) = wakes(db, "work_selected")
    assert json.loads(content.split("\n", 1)[1])["asked"]["intent"] == NEW_GOAL


def test_the_persons_start_answers_as_before(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)

    reply = act(db, whole.plan_id, "start", steps["Estimate"], user=True)

    assert holder(reply) == AUTHOR
    assert set(reply) == {"admission", "node", "step_hint"}


def test_a_parent_cannot_end_a_stop_in_its_helpers_plan(db):
    _whole, _phase, step, _started = held_step(db)
    attach(db, step, "helper")
    own = task(db, owner="helper")
    hold_id = paused(db, own, "helper")

    refused = act(db, service.get_node(own, db=db).plan_id, "resume_node", own, hold_id=hold_id)

    assert isinstance(refused, str) and "This plan is your worker's" in refused
    assert [found["id"] for found in holds.active_holds(own, db=db)] == [hold_id]


# A reviewer whose findings are posted in public


@pytest.mark.parametrize("how", ["pause", "schedule", "event", "outside", "prerequisite"])
def test_a_public_reviewers_reply_is_as_it_was(db, how):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    own = handed_task(db, service.ensure_plan("thread", "reviewer", db=db).id)
    call(db, "start", own, who="reviewer")
    resume = stop(db, how, own, "reviewer")
    edit(db, whole.id, intent=NEW_GOAL)

    reply = resume()

    assert holder(reply) == "reviewer"
    assert set(reply) - {"watch", "removed"} == {"admission", "node"}
    text = json.dumps(reply)
    assert not [said for said in (GOAL, NEW_GOAL, DONE) if said in text]


# One composer, asked once


def test_a_start_and_an_ended_stop_each_ask_the_one_composer_once(db, monkeypatch):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    asked_for: list[str] = []
    compose = handoff_brief.started

    def counted(connection, node, *args, **kwargs):
        asked_for.append(str(node["id"]))
        return compose(connection, node, *args, **kwargs)

    monkeypatch.setattr(handoff_brief, "started", counted)
    call(db, "start", steps["Estimate"])
    assert asked_for == [steps["Estimate"]]
    resume = stop(db, "blocker", steps["Estimate"])
    asked_for.clear()

    resume()

    assert asked_for == [steps["Estimate"]]


def test_a_failed_lookup_leaves_the_stop_ended(db, monkeypatch, caplog):
    _whole, _phase, step, _started = held_step(db)
    resume = stop(db, "blocker", step)
    monkeypatch.setattr("plans.asked.resolve", _boom)

    reply = resume()

    assert holder(reply) == AUTHOR
    assert "asked" not in reply
    assert len([record for record in caplog.records if record.name == "plans.asked"]) == 1
