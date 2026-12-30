"""The last version of what was asked that a worker reads is the current one, whatever the worker is doing.

A message can say what a task was when it was written: one held for the person is sent in the words they
released, and the task may have changed since. Each test admits such a message through the Turn runtime's
own admission, then reads what the worker's next Turn is given, in order.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from infra.database import get_db
from infra.thread_driver import admit_within, finish_turn
from infra.thread_input_types import HeldAdmission
from infra.thread_inputs import claim_safe_boundary, start_idle_turn
from plans import service
from plans.delegate_attach import choose_for_send
from plans.handed_message import RepeatedMessage
from tests.asked_helpers import GOAL
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import NEW_GOAL, TURN, edit, running, shop
from tests.test_asked_missed_edits import _plan_move, claim, hold
from tests.test_asked_outdated_hand_over import PARENT, sent, written
from tools.handed_task import with_task_line

__all__ = ["db"]


def held_message(db, title: str = "Estimate"):
    """A message handing a step on, written before the piece's goal changed."""
    whole, _phase, steps = shop(db)
    step, text = written(db, steps[title])
    edit(db, whole.id, intent=NEW_GOAL)
    return step, text


def goals(contents) -> list[str]:
    """Which goal each text a worker reads carries, in order."""
    return [
        name for text in contents
        for name in ([part for part, words in (("old", GOAL), ("new", NEW_GOAL)) if words in text])
    ]


def read(db, worker: str) -> None:
    """The worker's Turn ends, its input read."""
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id=? AND active_turn_id IS NOT NULL", (worker,))
    db.execute("UPDATE active_turns SET status='completed' WHERE thread_id=?", (worker,))
    db.commit()


def read_in(db, turn_id: str, worker: str = "helper") -> list[str]:
    return [row["content"] for row in db.execute(
        "SELECT content FROM messages WHERE thread_id=? AND active_turn_id=? AND input_order IS NOT NULL "
        "ORDER BY input_order", (worker, turn_id))]


def test_an_idle_workers_turn_starts_with_both(db):
    step, text = held_message(db)

    _handed, admission = sent(db, step, text)

    assert admission.batch.turn_id == "turn-1"
    assert goals(read_in(db, "turn-1")) == ["old", "new"]


@pytest.mark.parametrize("read", ["at its next step", "once that turn ends"])
def test_a_worker_in_the_middle_of_a_turn_takes_both_together(db, read):
    step, text = held_message(db)
    thread(db, "helper")
    running(db, "helper")

    _handed, admission = sent(db, step, text)
    assert admission.batch is None
    if read == "at its next step":
        claimed = claim_safe_boundary("helper", TURN, db=db)
        turn = TURN
    else:
        claimed = finish_turn(
            TURN, outcome="completed", ended_at="t", successor_turn_id="turn-next", boot_epoch="boot", db=db,
        ).successor
        turn = "turn-next"

    assert claimed is not None
    assert goals(read_in(db, turn)) == ["old", "new"]


def test_a_worker_held_for_a_restart_starts_with_both(db, monkeypatch):
    from automation import self_restart

    step, text = held_message(db)
    monkeypatch.setattr(self_restart, "restart_holds_new_work", lambda *, db=None: True)

    _handed, admission = sent(db, step, text)
    assert (admission.batch, admission.held_for_restart) == (None, True)
    # Startup recovery claims for itself while the restart still holds new work.
    assert start_idle_turn("helper", turn_id="turn-2", boot_epoch="boot-2", started_at="t", db=db) is not None

    assert goals(read_in(db, "turn-2")) == ["old", "new"]


@pytest.mark.usefixtures("signed_in_defaults")
def test_a_worker_at_its_usage_limit_starts_with_both(isolated_db):
    from connections import harness_usage
    from vendor_account_fixtures import default_receipt

    db = get_db()
    try:
        db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-1','Project','t','t')")
        thread(db, AUTHOR, spawned_by=None)
        step, text = held_message(db)
        thread(db, "helper", model="claude-code/sonnet")
        resets = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        harness_usage.record_limited(
            provider="claude-code", reason="weekly", resets_at=resets, source="test", db=db,
            receipt=default_receipt("claude-code", db=db))

        _handed, admission = sent(db, step, text)
        assert isinstance(admission.batch, HeldAdmission)
        db.execute("UPDATE threads SET model='native/model' WHERE id='helper'")
        db.execute("UPDATE messages SET target_model='native/model' WHERE thread_id='helper' AND target_model IS NOT NULL")
        db.commit()
        assert start_idle_turn("helper", turn_id="turn-2", boot_epoch="boot", started_at="t", db=db) is not None

        assert goals(read_in(db, "turn-2")) == ["old", "new"]
    finally:
        db.close()


@pytest.mark.parametrize("paused", [["helper"], [AUTHOR], [AUTHOR, "helper"]])
def test_a_message_starts_a_paused_workers_turn_with_both_and_the_resume_adds_nothing(db, paused):
    step, text = held_message(db)
    thread(db, "helper")
    for name in paused:
        _plan_move(db, name, "pause")

    _handed, admission = sent(db, step, text)

    assert admission.batch.turn_id == "turn-1"
    assert goals(read_in(db, "turn-1")) == ["old", "new"]
    read(db, "helper")
    for name in paused:
        _plan_move(db, name, "resume")
    assert claim(db) == []


def test_a_worker_whose_step_waits_on_an_answer_takes_both_together(db):
    whole, _phase, steps = shop(db)
    step, first = written(db, steps["Estimate"])
    second = with_task_line("One more thing.", step, AUTHOR)
    sent(db, step, first)
    read(db, "helper")
    hold(db, steps["Estimate"])
    edit(db, whole.id, intent=NEW_GOAL)

    again = choose_for_send(AUTHOR, "helper", steps["Estimate"], db=db)
    admit_within(
        RepeatedMessage(again, PARENT, second), "helper", role="user", content=second, intent="apply_now",
        message_id="second", turn_id="turn-2", boot_epoch="boot", admitted_at="t", db=db)

    assert goals(read_in(db, "turn-2")) == ["old", "new"]


def test_a_correction_left_behind_starts_no_paused_workers_turn_and_the_resume_tells_it(db):
    step, text = held_message(db)
    thread(db, "helper")
    _plan_move(db, "helper", "pause")
    sent(db, step, text)
    # What a worker too full for both does: the correction goes back to the queue.
    db.execute("UPDATE messages SET delivery_state='queued', active_turn_id=NULL "
               "WHERE thread_id='helper' AND id LIKE 'plan-wake:%'")
    read(db, "helper")

    assert start_idle_turn("helper", turn_id="turn-2", boot_epoch="boot", started_at="t", db=db) is None
    _plan_move(db, "helper", "resume")

    assert start_idle_turn("helper", turn_id="turn-3", boot_epoch="boot", started_at="t", db=db) is not None
    assert goals(read_in(db, "turn-3")) == ["new"]


# A message to a worker already on the task


def test_a_message_to_a_helper_already_on_the_task_does_not_say_what_was_asked(db):
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Estimate"])
    sent(db, step, text)

    again = choose_for_send(AUTHOR, "helper", steps["Estimate"], db=db)
    held = with_task_line("One more thing.", again, AUTHOR)
    edit(db, whole.id, intent=NEW_GOAL)

    assert again.already_attached
    assert goals([held]) == []
    assert steps["Estimate"] in held


@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("edited", ["before the first is sent", "between the two"])
def test_a_second_message_from_before_the_hand_over_is_corrected_again(db, edited, title):
    whole, _phase, steps = shop(db)
    step, first = written(db, steps[title])
    second = with_task_line("One more thing.", step, AUTHOR)
    version = "v1" if title == "Review" else None
    if edited == "before the first is sent":
        edit(db, whole.id, intent=NEW_GOAL)
    sent(db, step, first, version=version)
    if edited == "between the two":
        edit(db, whole.id, intent=NEW_GOAL)

    again = choose_for_send(AUTHOR, "helper", steps[title], db=db)
    admit_within(
        RepeatedMessage(again, PARENT, second), "helper", role="user", content=second, intent="apply_now",
        message_id="second", turn_id="turn-2", boot_epoch="boot", admitted_at="t", db=db)

    contents = [row["content"] for row in db.execute(
        "SELECT content FROM messages WHERE thread_id='helper' AND input_order IS NOT NULL ORDER BY input_order")]
    assert goals(contents) == ["old", "new", "old", "new"]


def test_a_second_message_that_is_still_true_brings_no_notice_and_a_retry_brings_no_second(db):
    whole, _phase, steps = shop(db)
    step, first = written(db, steps["Estimate"])
    second = with_task_line("One more thing.", step, AUTHOR)
    sent(db, step, first)

    def again(message_id: str) -> None:
        chosen = choose_for_send(AUTHOR, "helper", steps["Estimate"], db=db)
        admit_within(
            RepeatedMessage(chosen, PARENT, second), "helper", role="user", content=second, intent="apply_now",
            message_id=message_id, turn_id=f"turn-{message_id}", boot_epoch="boot", admitted_at="t", db=db)

    def told() -> list[str]:
        return goals(row["content"] for row in db.execute(
            "SELECT content FROM messages WHERE thread_id='helper' AND input_order IS NOT NULL ORDER BY input_order"))

    again("still-true")
    assert told() == ["old", "old"]
    edit(db, whole.id, intent=NEW_GOAL)
    again("outdated")
    once = told()
    again("outdated")
    assert once[-2:] == ["old", "new"]
    assert told() == once


def test_a_hand_over_that_is_refused_sends_nothing(db):
    step, text = held_message(db)
    thread(db, "helper")
    thread(db, "someone-else")
    service.ensure_plan("thread", "helper", db=db)
    sent(db, step, text, "someone-else")

    with pytest.raises(service.PlanError):
        sent(db, step, text, "helper", message_id="refused")

    assert db.execute("SELECT 1 FROM messages WHERE id='refused'").fetchone() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("edited", ["before the first is released", "between the two"])
async def test_two_messages_the_person_releases_each_end_on_the_current_goal(isolated_db, edited, title):
    from api.held_replies import _deliver
    from infra import held_replies
    from tools import delegation

    db = get_db()
    try:
        db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-1','Project','t','t')")
        thread(db, AUTHOR, spawned_by=None)
        whole, _phase, steps = shop(db)
        thread(db, "helper")
        running(db, "helper")
        chosen = choose_for_send(AUTHOR, "helper", steps[title], db=db)
        user = db.execute("SELECT user_id FROM threads WHERE id='helper'").fetchone()["user_id"]
        db.commit()
        held = [
            held_replies.hold(
                user_id=user, sender_thread_id=AUTHOR, recipient_thread_id="helper", via="tool",
                text=with_task_line(said, chosen, AUTHOR), plan_node_id=steps[title], idempotency_key=said,
                version="v1" if title == "Review" else None)
            for said in ("Go.", "One more thing.")
        ]

        async def release(row) -> None:
            stored = held_replies.get(row["id"], user, db=db)
            sent = await _deliver(
                stored, delegation._current_thread_context(AUTHOR),
                dict(db.execute("SELECT * FROM threads WHERE id='helper'").fetchone()))
            assert isinstance(sent, dict), sent

        if edited == "before the first is released":
            edit(db, whole.id, intent=NEW_GOAL)
        await release(held[0])
        if edited == "between the two":
            edit(db, whole.id, intent=NEW_GOAL)
        await release(held[1])

        assert claim_safe_boundary("helper", TURN, db=db) is not None
        assert goals(read_in(db, TURN)) == ["old", "new", "old", "new"]
    finally:
        db.close()
