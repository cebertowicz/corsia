"""An edit made after a message handing a task over was written is told once, right after that message.

A message to a worker the sender already has goes as it was written: one held for the person
can wait for days, and is sent in the words they released. So the write that sends it is where
it is compared with what the task says now. A new worker's first message is composed in that
write instead (``test_hand_over_one_write.py``).
"""

from __future__ import annotations

import pytest

from infra.thread_driver import admit_within
from infra.time import utc_now_iso
from plans import holds, service
from plans.delegate_attach import choose, choose_for_send
from plans.handed_message import LaterMessage
from tests.asked_helpers import GOAL, PUBLIC, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import edit, notices, shop
from tests.test_asked_missed_edits import _plan_move, claim, facts, hold
from tools.handed_task import with_task_line

__all__ = ["db"]

LEAD = "lead"
PARENT = {"id": AUTHOR, "user_id": "user-1", "project_id": "project-1"}


def written(db, node_id: str):
    """The chosen step and the message that hands it over."""
    step = choose(AUTHOR, node_id, db=db)
    return step, with_task_line("Go.", step, AUTHOR)


def sent(db, step, text: str, worker: str = "helper", *, version: str | None = None, message_id: str = "the-message",
         turn_id: str = "turn-1"):
    """The message admitted as a send admits it: the hand-over it made, and the admission."""
    thread(db, worker)
    handed = LaterMessage(step, PARENT, text, version=version)
    admission = admit_within(
        handed, worker, role="user", content=text, intent="apply_now", message_id=message_id, turn_id=turn_id,
        boot_epoch="boot", admitted_at=utc_now_iso(), db=db)
    return handed, admission


def told_with_it(db, worker: str = "helper") -> list[dict]:
    """The change notices the worker reads in the Turn the message started, all of them after the message."""
    turn = [row["id"] for row in db.execute(
        "SELECT id FROM messages WHERE thread_id=? AND active_turn_id='turn-1' ORDER BY input_order", (worker,))]
    found = {row["id"]: row["content"] for row in notices(db, worker)}
    assert set(found) <= set(turn[turn.index("the-message"):])
    return [facts(content) for content in found.values()]


@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_an_edit_after_the_message_was_written_is_told_right_after_it(db, edited):
    whole, phase, steps = shop(db)
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    step, text = written(db, steps["Estimate"])
    edit(db, node_id, intent="Changed before the attach.")

    handed, _admission = sent(db, step, text)

    (told,) = told_with_it(db)
    assert (told["node_id"], told["requirements_revision"]) == (node_id, 2)
    assert told["intent"] == "Changed before the attach."
    assert "helper" in handed.deferred.drives


def test_a_reviewers_brief_written_before_the_edit_is_corrected(db):
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Review"])
    edit(db, whole.id, acceptance_criteria="Both days, with the working shown.")

    sent(db, step, text, "reviewer")

    (told,) = told_with_it(db, "reviewer")
    assert told["acceptance_criteria"] == "Both days, with the working shown."


def test_a_public_reviewer_is_told_nothing_here_either(db):
    whole, _phase, steps = shop(db, PUBLIC)
    step, text = written(db, steps["Review"])
    edit(db, whole.id, intent="A private change.")

    sent(db, step, text, "reviewer", version="v1")

    assert notices(db, "reviewer") == []


@pytest.mark.parametrize(("title", "version"), [("Estimate", None), ("Review", "v1")])
def test_a_message_that_is_still_true_brings_no_notice(db, title, version):
    whole, _phase, steps = shop(db)
    edit(db, whole.id, intent="Changed before it was written.")
    step, text = written(db, steps[title])
    edit(db, task(db, title="Another task"), intent="Not this work.")

    sent(db, step, text, version=version)

    assert notices(db, "helper") == []


def test_an_edit_before_a_paused_worker_got_the_message_is_told_with_it_and_not_on_the_resume(db):
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Estimate"])
    edit(db, whole.id, intent="Changed before the attach.")
    thread(db, "helper")
    service.ensure_plan("thread", "helper", db=db)
    _plan_move(db, "helper", "pause")

    sent(db, step, text)

    (told,) = told_with_it(db)
    assert told["requirements_revision"] == 2
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE active_turn_id='turn-1'")
    db.execute("UPDATE active_turns SET status='completed'")
    db.commit()
    _plan_move(db, "helper", "resume")
    assert claim(db) == []


def test_a_held_message_sent_later_is_compared_with_the_task_as_it_is_then(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    _step, held = written(db, steps["Estimate"])
    edit(db, whole.id, intent="Changed while the message was held.")
    thread(db, "helper")
    step = choose_for_send(AUTHOR, "helper", steps["Estimate"], db=db)

    sent(db, step, held)

    (told,) = told_with_it(db)
    assert told["intent"] == "Changed while the message was held."


@pytest.mark.parametrize("edited", ["before the message is sent", "while the helper works", "while the step waits"])
def test_an_edit_of_the_task_the_piece_takes_its_goal_from_is_told(db, edited):
    thread(db, LEAD, spawned_by=None)
    source = task(db, owner=LEAD, title="Weekend plan", intent=GOAL)
    plan = service.ensure_plan("thread", AUTHOR, db=db)
    whole = service.add_node(
        plan.id, kind="phase", title="Sunday opening", acceptance_criteria="Estimated", intent_node_id=source, db=db)
    _phase, steps = run(db, parent=whole)
    step, text = written(db, steps["Estimate"])
    assert GOAL in text

    if edited == "before the message is sent":
        edit(db, source, actor=LEAD, intent="Changed at the source.")
        sent(db, step, text)
    else:
        sent(db, step, text)
        held = hold(db, steps["Estimate"]) if edited == "while the step waits" else None
        edit(db, source, actor=LEAD, intent="Changed at the source.")
        if held is not None:
            holds.clear(
                steps["Estimate"], held, expected_kind="blocked",
                expected_revision=service.get_node(steps["Estimate"], db=db).revision,
                actor_id=AUTHOR, provenance="test", db=db)

    (told,) = [facts(row["content"]) for row in notices(db, "helper")]
    assert (told["node_id"], told["intent"]) == (source, "Changed at the source.")
