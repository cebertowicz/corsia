"""What was asked comes back with a task: when it is started, selected, returned or sent back.

Every write goes through the real plan boundary, and every notice is read from the
thread's own input queue.
"""

from __future__ import annotations

import json

import pytest

from plans import asked, service
from tests.asked_helpers import DONE, GOAL, PUBLIC, RUN_GOAL, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, act, harvest, submit, wakes

__all__ = ["db"]

APPLIES = (
    "Whether you do this work or judge it, the work has to meet every line of these acceptance_criteria that "
    "your part touches. Read them all before you go on, not only at the end."
)
APPLIES_CUT = (
    "Whether you do this work or judge it, the work has to meet every line of those acceptance criteria that "
    "your part touches."
)
HOW = (
    "intent and acceptance_criteria are the task's and current: they win where run_goal conflicts. "
    "A condition only in run_goal still applies; name it in your result."
)
CAP = 2048
RETURNED = "[CORSIA plan] The work delegated for {title} has returned and awaits your verdict."
AGAINST = "[CORSIA plan] The work delegated for {title} has returned and awaits your verdict against what was asked."


def size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def whole_block(whole, phase, *, in_hand: bool = True) -> dict:
    """The block; one about work its reader does not have in hand says nothing of meeting the list."""
    return ({"applies_to_your_work": APPLIES} if in_hand else {}) | {
        "node_id": whole.id, "title": "Sunday opening", "requirements_revision": 1,
        "intent": GOAL, "acceptance_criteria": DONE,
        "run_goal": {"node_id": phase.id, "requirements_revision": 1, "intent": RUN_GOAL}, "how_to_read": HOW,
    }


def facts(content: str) -> dict:
    return json.loads(content.split("\n", 1)[1])


def done(db, plan_id: str, node_id: str, *, who: str = AUTHOR) -> dict:
    result = act(db, plan_id, "mark_done", node_id, as_thread=who, evidence="Built and checked",
                 verification_result="passed")
    assert isinstance(result, dict), result
    return result


def _boom(*_args, **_kwargs):
    raise RuntimeError("the lookup failed")


# The reply to a start


def test_starting_a_workflow_step_brings_the_piece(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)

    reply = act(db, whole.plan_id, "start", steps["Estimate"])

    assert reply["asked"] == whole_block(whole, phase)


def test_starting_a_plain_task_brings_only_its_own_fields(db):
    own = task(db, intent=GOAL)

    reply = act(db, service.get_node(own, db=db).plan_id, "start", own)

    assert "asked" not in reply
    assert reply["node"]["intent"] == GOAL


def test_starting_a_helpers_own_task_brings_the_piece_it_was_handed(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")

    reply = act(db, service.get_node(own, db=db).plan_id, "start", own, as_thread="helper")

    assert reply["asked"] == whole_block(whole, phase)


def test_a_repeated_a_refused_and_somebody_elses_start_bring_nothing_new(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    assert "asked" in act(db, whole.plan_id, "start", steps["Estimate"])

    repeated = act(db, whole.plan_id, "start", steps["Estimate"])
    refused = act(db, whole.plan_id, "start", steps["Review"])
    for reply in (repeated, refused):
        assert "asked" not in (reply if isinstance(reply, dict) else {})

    other = piece(db, owner="grandparent")
    _run, theirs = run(db, parent=other, owner="grandparent")
    persons = act(db, other.plan_id, "start", theirs["Estimate"], user=True)
    assert isinstance(persons, dict) and "asked" not in persons


# The result of a close, beside ``next``


def test_a_plain_task_shows_its_goal_in_its_own_row(db):
    first, second = task(db, title="First"), task(db, title="Second", intent=GOAL)
    plan_id = service.get_node(first, db=db).plan_id
    act(db, plan_id, "start", first)
    service.transition_node(second, "active", db=db)
    db.commit()

    result = done(db, plan_id, first)

    selected = result["next"]["selected"]
    assert selected["id"] == second
    assert selected["intent"] == GOAL and selected["acceptance_criteria"] == "Second: done"
    assert "asked" not in result
    assert size(result["next"]) <= CAP


@pytest.mark.parametrize(("lines", "cut"), [(44, False), (120, True)])
def test_a_plain_tasks_goal_with_no_room_goes_beside_the_block_and_is_never_trimmed(db, lines, cut):
    goal = "Tell the owner whether it pays. " * 15
    first, second = task(db, title="First"), task(db, title="Second", intent=goal)
    service.touch_node(db, second, acceptance_criteria="Count every till by hand. " * lines)
    for number in range(3):  # their rows take the room the goal would have had in its own
        task(db, title=f"Another piece of work, number {number}")
    plan_id = service.get_node(first, db=db).plan_id
    act(db, plan_id, "start", first)
    service.transition_node(second, "active", db=db)
    db.commit()

    result = done(db, plan_id, first)

    assert "intent" not in result["next"]["selected"]
    assert size(result["next"]) <= CAP
    assert size(result["asked"]) <= CAP
    if cut:
        assert f"plan_read(node_id='{second}')" in result["asked"]["cut"]
        assert "intent" not in result["asked"] and result["asked"]["applies_to_your_work"] == APPLIES_CUT
    else:
        assert result["asked"]["intent"] == service.get_node(second, db=db).intent


def test_a_plain_task_with_no_goal_of_its_own_adds_nothing(db):
    first, second = task(db, title="First"), task(db, title="Second")
    plan_id = service.get_node(first, db=db).plan_id
    act(db, plan_id, "start", first)
    service.transition_node(second, "active", db=db)
    db.commit()

    result = done(db, plan_id, first)

    assert result["next"]["selected"]["id"] == second
    assert "intent" not in result["next"]["selected"] and "asked" not in result


def test_the_next_workflow_step_brings_the_piece_beside_the_block(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    act(db, whole.plan_id, "start", steps["Estimate"])

    result = act(
        db, whole.plan_id, "mark_done", steps["Estimate"], evidence="Built and checked",
        verification_result="passed", next_node_id=steps["Review"],
    )

    assert result["next"]["selected"]["id"] == steps["Review"]
    assert result["asked"] == whole_block(whole, phase)
    assert "intent" not in result["next"]["selected"]
    assert size(result["next"]) <= CAP


def test_a_helpers_next_own_task_brings_the_piece(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    first, second = task(db, owner="helper", title="First"), task(db, owner="helper", title="Second")
    plan_id = service.get_node(first, db=db).plan_id
    act(db, plan_id, "start", first, as_thread="helper")
    service.transition_node(second, "active", db=db)
    db.commit()

    result = done(db, plan_id, first, who="helper")

    assert result["next"]["selected"]["id"] == second
    assert result["asked"] == whole_block(whole, phase)


def test_somebody_elses_close_brings_it_to_the_executor_alone(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    first = task(db, title="First")
    act(db, whole.plan_id, "start", first)
    service.transition_node(steps["Estimate"], "active", db=db)
    db.commit()

    result = act(db, whole.plan_id, "close_node", first, user=True, reason="Not needed")

    assert isinstance(result, dict), result
    assert "asked" not in result
    (content,) = wakes(db, "work_selected")
    assert content.split("\n")[0] == "[CORSIA plan] Estimate is now your current task."
    assert facts(content)["next"]["selected"]["id"] == steps["Estimate"]
    assert facts(content)["asked"] == whole_block(whole, phase)


# Returned work


def _returned(db, *, steps=None):
    whole = piece(db)
    phase, found = run(db, parent=whole) if steps is None else run(db, parent=whole, steps=steps)
    attach(db, found["Estimate"], "helper")
    submit(db, "helper")
    assert found["Estimate"] in harvest(db)
    return whole, phase, found


def test_returned_work_comes_back_with_what_was_asked(db):
    whole, phase, _steps = _returned(db)

    (content,) = wakes(db, "child_returned")

    assert content.split("\n")[0] == AGAINST.format(title="Estimate")
    assert facts(content)["asked"] == whole_block(whole, phase, in_hand=False)


def test_the_author_of_a_public_review_gets_its_own_goal_back(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    submit(db, "reviewer", verdict="fail")
    harvest(db)

    told = wakes(db, "child_returned")

    assert told and facts(told[-1])["asked"] == whole_block(whole, phase, in_hand=False)


def test_returned_work_carries_one_asked_about_itself_while_another_piece_is_in_hand(db):
    other = piece(db, title="Winter hours", goal="Set the winter hours.", done="Hours are set")
    _run, theirs = run(db, parent=other)
    act(db, other.plan_id, "start", theirs["Estimate"])
    whole, phase, _steps = _returned(db)

    (content,) = wakes(db, "child_returned")

    assert facts(content)["next"]["selected"]["id"] == theirs["Estimate"]
    assert facts(content)["asked"] == whole_block(whole, phase, in_hand=False)


# Sent back


def test_work_sent_back_brings_what_was_asked_beside_the_feedback(db):
    whole, phase, steps = _returned(db)

    act(db, whole.plan_id, "reject", steps["Estimate"], feedback="Count the Saturday movers out.")

    (content,) = wakes(db, "revision_requested", "helper")
    told = facts(content)
    assert told["revision"]["feedback"] == "Count the Saturday movers out."
    assert told["asked"] == whole_block(whole, phase)


# A reviewer whose findings are posted in public


def _public(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    seeded = db.execute(
        "SELECT n.id,n.plan_id FROM plan_nodes n JOIN plans p ON p.id=n.plan_id WHERE p.owner_id='reviewer'",
    ).fetchone()
    return whole, steps, seeded


def test_a_public_reviewers_start_and_next_task_are_as_they_were(db):
    _whole, _steps, seeded = _public(db)
    reply = act(db, seeded["plan_id"], "start", seeded["id"], as_thread="reviewer")
    assert "asked" not in reply and GOAL not in json.dumps(reply)
    own = task(db, owner="reviewer", title="Second", intent="Sum the refunds.")
    service.transition_node(own, "active", db=db)
    db.commit()

    result = act(db, seeded["plan_id"], "close_node", seeded["id"], as_thread="reviewer", reason="Split up")

    assert result["next"]["selected"]["id"] == own
    assert set(result["next"]["selected"]) == {
        "id", "title", "state", "wait", "revision", "how", "acceptance_criteria"}
    assert "asked" not in result


def test_a_public_reviewers_selected_notice_is_as_it_was(db):
    _whole, _steps, seeded = _public(db)
    act(db, seeded["plan_id"], "start", seeded["id"], as_thread="reviewer")
    own = task(db, owner="reviewer", title="Second", intent="Sum the refunds.")
    service.transition_node(own, "active", db=db)
    db.commit()

    act(db, seeded["plan_id"], "close_node", seeded["id"], user=True, reason="Split up")

    (content,) = wakes(db, "work_selected", "reviewer")
    told = facts(content)
    assert told["next"]["selected"]["id"] == own
    assert "asked" not in told and "intent" not in told["next"]["selected"]


def test_a_public_review_sent_back_is_as_it_was(db):
    whole, steps, _seeded = _public(db)
    submit(db, "reviewer", verdict="fail")
    harvest(db)

    result = act(db, whole.plan_id, "reject", steps["Review"], feedback="Look again.", version="v2")

    assert isinstance(result, dict), result
    told = [facts(content) for content in wakes(db, "revision_requested", "reviewer")]
    assert told
    for fact in told:
        assert set(fact) == {"revision", "next"}
        assert GOAL not in json.dumps(fact)


# A lookup that fails


def test_a_failed_lookup_leaves_the_start_as_it_was(db, monkeypatch, caplog):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    monkeypatch.setattr(asked, "resolve", _boom)

    reply = act(db, whole.plan_id, "start", steps["Estimate"])

    assert reply["admission"]["selection"] is not None and "asked" not in reply
    assert _logged(caplog) == 1


def test_a_failed_lookup_leaves_the_close_and_the_selected_notice_as_they_were(db, monkeypatch, caplog):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    first = task(db, title="First")
    act(db, whole.plan_id, "start", first)
    service.transition_node(steps["Estimate"], "active", db=db)
    db.commit()
    monkeypatch.setattr(asked, "resolve", _boom)

    result = done(db, whole.plan_id, first)

    assert result["next"]["selected"]["id"] == steps["Estimate"] and "asked" not in result
    assert _logged(caplog) == 1


def test_a_failed_lookup_leaves_returned_and_sent_back_work_as_they_were(db, monkeypatch, caplog):
    monkeypatch.setattr(asked, "resolve", _boom)
    whole, _phase, steps = _returned(db)

    (content,) = wakes(db, "child_returned")
    assert content.split("\n")[0] == RETURNED.format(title="Estimate")
    assert "asked" not in facts(content)
    assert _logged(caplog) == 1
    caplog.clear()

    result = act(db, whole.plan_id, "reject", steps["Estimate"], feedback="Again.")
    assert isinstance(result, dict), result
    (content,) = wakes(db, "revision_requested", "helper")
    assert set(facts(content)) == {"revision", "next"}
    assert _logged(caplog) >= 1


def _logged(caplog) -> int:
    return len([record for record in caplog.records if record.name == "plans.asked"])
