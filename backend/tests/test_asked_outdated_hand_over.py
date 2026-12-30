"""An edit made after a hand-over's message was written, and before its worker was attached, is told once.

The message is composed when the task is chosen. A new worker starts on it before it is
attached, and a reply held for the person can wait for days, so the attach is where the
message is compared with what the task says now.
"""

from __future__ import annotations

import pytest

from plans import service
from plans.delegate_attach import Step, choose, choose_for_send, hand_over
from tests.asked_helpers import PUBLIC, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import edit, notices, shop
from tests.test_asked_missed_edits import _plan_move, claim, only
from tools.handed_task import with_task_line

__all__ = ["db"]

PARENT = {"id": AUTHOR, "user_id": "user-1", "project_id": "project-1"}


def written(db, node_id: str):
    """The chosen step and the message its new worker starts on."""
    step = choose(AUTHOR, node_id, db=db)
    return step, with_task_line("Go.", step, AUTHOR)


def attached(db, step, text: str, worker: str = "helper", version: str | None = None):
    thread(db, worker)
    deferred = hand_over(step, worker, PARENT, text=text, version=version, db=db)
    db.commit()
    return deferred


@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_an_edit_between_the_message_and_the_attach_is_told_to_the_new_worker(db, edited):
    whole, phase, steps = shop(db)
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    step, text = written(db, steps["Estimate"])
    edit(db, node_id, intent="Changed before the attach.")

    deferred = attached(db, step, text)

    told = only(db)
    assert (told["node_id"], told["requirements_revision"]) == (node_id, 2)
    assert told["intent"] == "Changed before the attach."
    assert "helper" in deferred.drives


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


@pytest.mark.asyncio
async def test_both_delegate_tools_hand_the_attach_the_message_they_send(monkeypatch):
    from tools import delegate_send, delegate_task

    seen = []

    async def direct(call, *args):
        return call(*args)

    def attach(*_args, via, text, **_kwargs):
        seen.append((via, text))
        raise service.PlanError("stop here")

    monkeypatch.setattr("plans.public.hand_over_delegated_step", attach)
    monkeypatch.setattr(delegate_task, "run_in_db", direct)
    monkeypatch.setattr(delegate_send.delegation, "run_in_db", direct)
    step = Step("plan", "node", "Title")

    await delegate_task._hand_over(step, "helper", PARENT, None, text="The first message.")
    await delegate_send.deliver(step, "The held message.", "helper", {}, AUTHOR, PARENT, "node", {})

    assert seen == [("delegate_task", "The first message."), ("delegate_send", "The held message.")]
