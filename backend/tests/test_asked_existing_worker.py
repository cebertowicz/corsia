"""A message to a worker the sender already has names the read of what was asked and copies none of it.

Such a message can wait before it is read: for the person to release it, or in the worker's queue. A
copy could be out of date by then, and a read cannot. Only a new worker's first message copies what
was asked (``test_asked_hand_over.py``), in the write that attaches it (``test_hand_over_one_write.py``).
"""

from __future__ import annotations

import pytest

from infra.database import get_db
from infra.thread_inputs import claim_safe_boundary
from plans import holds, service
from plans.delegate_attach import choose_for_send
from tests.asked_helpers import (
    GOAL, RUN_GOAL, attach, message, piece, plain_line, reviewer_text, run, task,
)
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import LONG, NEW_GOAL, TURN, edit, notices, running, shop
from tests.test_asked_missed_edits import _plan_move, claim, facts, hold
from tools.handed_task import with_task_line

__all__ = ["db"]

LEAD = "lead"


def read_line(piece_id: str, run_id: str | None = None) -> str:
    line = (
        f"What was asked and Done when: plan_read(thread_id='{AUTHOR}', node_id='{piece_id}') returns them as they "
        "are now. Read them before you judge; if you can't, say so in your result."
    )
    return line if run_id is None else (
        f"{line} plan_read(thread_id='{AUTHOR}', node_id='{run_id}') returns the workflow's own goal.")


def goals(contents) -> list[str]:
    """Which goal each text a worker reads carries, in order."""
    return [name for text in contents for name, words in (("old", GOAL), ("new", NEW_GOAL)) if words in text]


# --- what the message says ---


@pytest.mark.parametrize("on_it", [False, True])
def test_a_helper_is_told_its_task_and_the_read(db, on_it):
    _whole, _phase, steps = shop(db)
    if on_it:
        attach(db, steps["Estimate"], "helper")
    else:
        thread(db, "helper")

    assert message(db, steps["Estimate"], worker="helper") == f"Go.\n\n{plain_line(steps['Estimate'], 'Estimate')}"


@pytest.mark.parametrize("done", ["short", "long"])
def test_a_reviewer_new_to_the_step_is_told_the_read_in_its_brief(db, done):
    whole, phase, steps = shop(db)
    if done == "long":
        edit(db, whole.id, acceptance_criteria=LONG)
    thread(db, "reviewer")

    assert message(db, steps["Review"], worker="reviewer") == reviewer_text(
        steps["Review"], read_line(whole.id, phase.id))


def test_a_review_with_no_goal_of_its_own_run_names_one_read(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, goal=GOAL)
    thread(db, "reviewer")

    assert message(db, steps["Review"], worker="reviewer") == reviewer_text(steps["Review"], read_line(whole.id))


def test_a_reviewer_that_can_only_read_files_gets_the_runs_goal_in_words(db):
    """It has no plan tool, so a brief that only named the read would tell it nothing."""
    _whole, _phase, steps = shop(db)
    thread(db, "reviewer")
    db.execute("UPDATE threads SET confinement='untrusted', confined_read_dirs='[\"/shop\"]' WHERE id='reviewer'")
    db.commit()

    assert message(db, steps["Review"], worker="reviewer") == reviewer_text(
        steps["Review"], f"What was asked: {RUN_GOAL}")


def test_a_reviewer_already_on_the_step_is_told_only_its_task(db):
    _whole, _phase, steps = shop(db)
    attach(db, steps["Review"], "reviewer")

    assert message(db, steps["Review"], worker="reviewer") == f"Go.\n\n{plain_line(steps['Review'], 'Review')}"


# --- whenever it is read, nothing in it is out of date ---


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("edited", ["before the first is released", "between the two"])
async def test_messages_the_person_releases_later_say_nothing_out_of_date(isolated_db, edited, title):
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
        read = [row["content"] for row in db.execute(
            "SELECT content FROM messages WHERE thread_id='helper' AND active_turn_id=? AND input_order IS NOT NULL "
            "ORDER BY input_order", (TURN,))]
        assert sum(steps[title] in text for text in read) >= 2
        assert goals(read) == ([] if edited == "before the first is released" else ["new"])
    finally:
        db.close()


def test_an_edit_before_a_paused_helper_got_the_task_is_not_told_again_on_the_resume(db):
    whole, _phase, steps = shop(db)
    edit(db, whole.id, intent=NEW_GOAL)
    thread(db, "helper")
    _plan_move(db, "helper", "pause")

    attach(db, steps["Estimate"], "helper")
    _plan_move(db, "helper", "resume")

    assert claim(db) == []


# --- once it is on the task, a change is told ---


@pytest.mark.parametrize("edited", ["while the helper works", "while the step waits"])
def test_an_edit_of_the_task_the_piece_takes_its_goal_from_is_told(db, edited):
    thread(db, LEAD, spawned_by=None)
    source = task(db, owner=LEAD, title="Weekend plan", intent=GOAL)
    plan = service.ensure_plan("thread", AUTHOR, db=db)
    whole = service.add_node(
        plan.id, kind="phase", title="Sunday opening", acceptance_criteria="Estimated", intent_node_id=source, db=db)
    _phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")

    held = hold(db, steps["Estimate"]) if edited == "while the step waits" else None
    edit(db, source, actor=LEAD, intent="Changed at the source.")
    if held is not None:
        holds.clear(
            steps["Estimate"], held, expected_kind="blocked",
            expected_revision=service.get_node(steps["Estimate"], db=db).revision,
            actor_id=AUTHOR, provenance="test", db=db)

    (told,) = [facts(row["content"]) for row in notices(db, "helper")]
    assert (told["node_id"], told["intent"]) == (source, "Changed at the source.")
