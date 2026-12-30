"""An edit made after a message handing a task over was written is told once, right after that message.

A message to a worker the sender already has goes as it was written: one held for the person
can wait for days, and is sent in the words they released. So the write that sends it is where
it is compared with what the task says now. A new worker's first message is composed in that
write instead (``test_hand_over_one_write.py``).
"""

from __future__ import annotations

import pytest

from infra.input_admission import accept_thread_input
from plans import service
from plans.delegate_attach import choose, choose_for_send
from plans.handed_message import LaterMessage
from tests.asked_helpers import PUBLIC, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.input_write_helpers import sent_within
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import edit, notices, shop
from tests.test_asked_missed_edits import _plan_move, claim, only
from tools.handed_task import with_task_line

__all__ = ["db"]

PARENT = {"id": AUTHOR, "user_id": "user-1", "project_id": "project-1"}


def written(db, node_id: str):
    """The chosen step and the message that hands it over."""
    step = choose(AUTHOR, node_id, db=db)
    return step, with_task_line("Go.", step, AUTHOR)


def attached(db, step, text: str, worker: str = "helper", version: str | None = None) -> LaterMessage:
    thread(db, worker)
    handed = LaterMessage(step, PARENT, text, version=version)
    sent = sent_within(handed, worker, text, lambda words: accept_thread_input(
        worker, role="user", content=words, intent="apply_now", message_id="the-message", db=db), db=db)
    assert sent == text
    return handed


@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_an_edit_after_the_message_was_written_is_told_right_after_it(db, edited):
    whole, phase, steps = shop(db)
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    step, text = written(db, steps["Estimate"])
    edit(db, node_id, intent="Changed before the attach.")

    handed = attached(db, step, text)

    told = only(db)
    assert (told["node_id"], told["requirements_revision"]) == (node_id, 2)
    assert told["intent"] == "Changed before the attach."
    assert "helper" in handed.deferred.drives
    queue = [row["id"] for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='helper' AND input_order IS NOT NULL ORDER BY input_order")]
    assert queue.index("the-message") < queue.index(notices(db, "helper")[0]["id"])


def test_a_reviewers_brief_written_before_the_edit_is_corrected(db):
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Review"])
    edit(db, whole.id, acceptance_criteria="Both days, with the working shown.")

    attached(db, step, text, "reviewer")

    assert only(db, "reviewer")["acceptance_criteria"] == "Both days, with the working shown."


def test_a_public_reviewer_is_told_nothing_here_either(db):
    whole, _phase, steps = shop(db, PUBLIC)
    step, text = written(db, steps["Review"])
    edit(db, whole.id, intent="A private change.")

    attached(db, step, text, "reviewer", version="v1")

    assert notices(db, "reviewer") == []


@pytest.mark.parametrize(("title", "version"), [("Estimate", None), ("Review", "v1")])
def test_a_message_that_is_still_true_brings_no_notice(db, title, version):
    whole, _phase, steps = shop(db)
    edit(db, whole.id, intent="Changed before it was written.")
    step, text = written(db, steps[title])
    edit(db, task(db, title="Another task"), intent="Not this work.")

    attached(db, step, text, version=version)

    assert notices(db, "helper") == []


def test_an_edit_missed_while_the_plan_is_paused_is_told_on_the_resume(db):
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Estimate"])
    edit(db, whole.id, intent="Changed before the attach.")
    thread(db, "helper")
    service.ensure_plan("thread", "helper", db=db)
    _plan_move(db, "helper", "pause")

    attached(db, step, text)
    assert claim(db) == []
    _plan_move(db, "helper", "resume")

    assert only(db)["requirements_revision"] == 2


def test_a_held_message_sent_later_is_compared_with_the_task_as_it_is_then(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    _step, held = written(db, steps["Estimate"])
    edit(db, whole.id, intent="Changed while the message was held.")
    thread(db, "helper")
    step = choose_for_send(AUTHOR, "helper", steps["Estimate"], db=db)

    attached(db, step, held)

    assert only(db)["intent"] == "Changed while the message was held."
