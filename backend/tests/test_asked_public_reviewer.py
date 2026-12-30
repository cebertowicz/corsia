"""The hand-over of a review whose findings are posted in public keeps its plain text.

A review step that names a settle script posts what its reviewer finds where people
outside the project can read it. The message that hands it over is byte for byte what
it was before what was asked travelled with the work, on every route. So is a message
handing that reviewer another step of the same piece while the review step still names
it, and one handing on a task from under the review.
"""

from __future__ import annotations

import json

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from plans import mutations, service, workflow_fields
from tests.asked_helpers import (
    PUBLIC, RUN_GOAL, asked_lines, attach, message, piece, plain_line, reviewer_head,
    reviewer_text, run, run_lines, seeded, task,
)
from tests.child_parent_notice_helpers import db
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, act, harvest, revision_of, submit, thread
from tests.test_asked_existing_worker import read_line
from tests.test_delegate_send_plan_step import _WORKER, _seed, _send_to, sent  # noqa: F401
from tests.test_delegate_task_plan_step import _first_input, _receipt, _seed_parent, spawned  # noqa: F401

__all__ = ["db"]

#: The brief as it was: the run's goal alone, with no revision and no list.
TODAY = f"What was asked: {RUN_GOAL}"
STEP = {"id": "check", "title": "Check", "check": "Checked", "by": "reviewer", "difficulty": "routine"}


@pytest.mark.asyncio
async def test_delegate_task_sends_the_public_reviewer_todays_text(deleg_db, spawned):
    _seed_parent(deleg_db)
    _phase, steps = run(deleg_db, parent=piece(deleg_db, "parent-1"), owner="parent-1", steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=deleg_db)
    deleg_db.commit()
    worker = (await _receipt(plan_node_id=steps["Review"], version="v1"))["thread_id"]

    expected = reviewer_text(steps["Review"], TODAY, "parent-1").removesuffix("Go.") + "do the work"
    assert _first_input(deleg_db, worker) == expected
    assert seeded(deleg_db, worker) == reviewer_head(TODAY)


@pytest.mark.asyncio
async def test_delegate_send_sends_the_public_reviewer_todays_text(deleg_db, sent):
    _seed(deleg_db)
    _phase, steps = run(deleg_db, parent=piece(deleg_db, "parent-1"), owner="parent-1", steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=deleg_db)
    deleg_db.commit()

    receipt = json.loads(await _send_to(plan_node_id=steps["Review"], version="v1"))

    assert receipt["plan_task"]["attached"] is True
    expected = reviewer_text(steps["Review"], TODAY, "parent-1").removesuffix("Go.") + "one more thing"
    assert sent == [(_WORKER, expected)]
    assert seeded(deleg_db, _WORKER) == reviewer_head(TODAY)


@pytest.mark.parametrize("operation", ["attach_spawned_thread", "replace_spawned_thread"])
def test_attach_and_replace_seed_the_public_reviewer_todays_text(db, operation):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    if operation == "replace_spawned_thread":
        attach(db, steps["Review"], "earlier", version="v1")
    thread(db, "reviewer")

    result = act(db, whole.plan_id, operation, steps["Review"], spawned_thread_id="reviewer", version="v1")

    assert isinstance(result, dict), result
    assert seeded(db, "reviewer") == reviewer_head(TODAY)


def _finished_public_review(db, whole) -> dict:
    """``reviewer`` returned a settle-script review of ``whole``, and that step is finished."""
    _phase, steps = run(db, parent=whole, steps=[*PUBLIC, STEP])
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    submit(db, "reviewer", verdict="pass")
    harvest(db)
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (steps["Review"],))
    db.commit()
    return steps


def test_a_finished_public_reviewer_gets_todays_text_for_another_step_of_the_piece(db):
    whole = piece(db)
    steps = _finished_public_review(db, whole)
    _phase, later = run(db, parent=whole, goal="Second run's goal.")

    assert message(db, steps["Estimate"], worker="reviewer") == f"Go.\n\n{plain_line(steps['Estimate'], 'Estimate')}"
    assert message(db, later["Estimate"], worker="reviewer") == f"Go.\n\n{plain_line(later['Estimate'], 'Estimate')}"
    assert message(db, later["Review"], worker="reviewer") == reviewer_text(
        later["Review"], "What was asked: Second run's goal.")
    attach(db, later["Review"], "reviewer")
    assert seeded(db, "reviewer") == reviewer_head("What was asked: Second run's goal.")


@pytest.mark.parametrize("reviewed", ["the source", "the piece that takes it", "another that takes it"])
def test_a_finished_reviewer_gets_the_plain_text_for_a_piece_with_the_same_goal(db, reviewed):
    source = piece(db, title="Weekend plan")
    plan = service.ensure_plan("thread", AUTHOR, db=db)

    def taking(title: str):
        return service.add_node(
            plan.id, kind="phase", title=title, acceptance_criteria=f"{title}: done", intent_node_id=source.id, db=db)

    one, two = taking("Sunday opening"), taking("Sunday staffing")
    before, now = {"the source": (source, one), "the piece that takes it": (one, source)}.get(reviewed, (one, two))
    _finished_public_review(db, before)
    _phase, steps = run(db, parent=now)

    assert message(db, steps["Estimate"], worker="reviewer") == f"Go.\n\n{plain_line(steps['Estimate'], 'Estimate')}"
    assert message(db, steps["Review"], worker="reviewer") == reviewer_text(steps["Review"], TODAY)
    attach(db, steps["Review"], "reviewer")
    assert seeded(db, "reviewer") == reviewer_head(TODAY)


def test_a_finished_public_reviewer_gets_the_new_text_for_a_different_piece(db):
    _finished_public_review(db, piece(db))
    other = piece(db, title="Winter hours", goal="Set the winter hours.", done="Hours are set")
    phase, steps = run(db, parent=other)

    assert message(db, steps["Review"], worker="reviewer") == reviewer_text(
        steps["Review"], read_line(other.id, phase.id))
    attach(db, steps["Review"], "reviewer")
    assert seeded(db, "reviewer") == reviewer_head(
        asked_lines(other, goal="Set the winter hours.", done="Hours are set") + run_lines())


def test_another_worker_on_the_same_piece_still_gets_the_new_text(db):
    whole = piece(db)
    steps = _finished_public_review(db, whole)

    assert asked_lines(whole) in message(db, steps["Estimate"])


def test_an_open_public_review_beside_another_step_withholds_that_step_too(db):
    """Attach refuses a second open step, so this state is written directly."""
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET spawned_thread_id='reviewer' WHERE id=?", (steps["Estimate"],))
    db.commit()

    assert message(db, steps["Estimate"], worker="reviewer") == f"Go.\n\n{plain_line(steps['Estimate'], 'Estimate')}"


def test_a_task_handed_on_from_under_a_public_review_keeps_the_plain_line(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")
    first = task(db, owner="reviewer")
    assert message(db, first, sender="reviewer") == f"Go.\n\n{plain_line(first, 'Count the tills', 'reviewer')}"

    attach(db, first, "second", sender="reviewer")
    deeper = task(db, owner="second")
    assert message(db, deeper, sender="second") == f"Go.\n\n{plain_line(deeper, 'Count the tills', 'second')}"


def test_a_finished_public_reviewers_own_helper_gets_the_plain_line(db):
    whole = piece(db)
    steps = _finished_public_review(db, whole)
    attach(db, steps["Estimate"], "reviewer")
    own = task(db, owner="reviewer")

    assert message(db, own, sender="reviewer") == f"Go.\n\n{plain_line(own, 'Count the tills', 'reviewer')}"


def test_a_sent_back_public_review_keeps_its_settle_script_and_todays_text(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    submit(db, "reviewer", verdict="fail")
    harvest(db)

    result = act(db, whole.plan_id, "reject", steps["Review"], feedback="Look again.", version="v2")

    assert isinstance(result, dict), result
    (revision,) = revision_of(db, steps["Review"])
    assert workflow_fields.creation_payload(db, revision["id"])["workflow_settle"] == "post-findings"
    mutations.replace_spawned_thread(revision["id"], _new(db, "fresh"), version="v2", db=db)
    assert seeded(db, "fresh") == reviewer_head(TODAY)


def _new(db, name: str) -> str:
    thread(db, name)
    return name
