"""Reading the task an agent has in hand, or was handed, brings the goal and done-when list of the piece above it.

An agent that looks its task up to check for conditions reads that task's row, which
says only what the one part does. Any other read stays as it was.
"""

from __future__ import annotations

import json

import pytest

from plans import admission, service
from plans.boundary import PlanActor
from plans.current import addressed_to, read_current_status
from plans.status import node_detail
from tests.asked_helpers import DONE, GOAL, PUBLIC, RUN_GOAL, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR
from tests.test_asked_back_in_hand import APPLIES, APPLIES_CUT, HOW
from tests.test_current_plan_bounded_read import _tool_env

__all__ = ["db"]


def _actor(thread_id: str) -> PlanActor:
    return PlanActor(thread_id, "user-1", "project-1")


def _read(db, node_id: str, *, reader: str = AUTHOR, owner: str | None = None) -> dict:
    """One task as ``plan_read(node_id=...)`` answers ``reader``, from ``owner``'s plan when it is not its own."""
    found = read_current_status(actor=_actor(reader), node_id=node_id, thread_id=owner, db=db)
    return found if owner is None else addressed_to(found, owner, db=db)


def _start(db, node_id: str, thread_id: str = AUTHOR) -> None:
    admission.activate(
        node_id, expected_revision=service._node_row(db, node_id)["revision"], actor_id=thread_id,
        provenance="test", db=db,
    )
    db.commit()


def _whole(phase, **more) -> dict:
    return {
        "node_id": phase.id, "title": phase.title, "requirements_revision": phase.requirements_revision,
        "intent": GOAL, "acceptance_criteria": DONE, "applies_to_your_work": APPLIES, **more,
    }


def test_the_task_in_hand_brings_the_piece_above_it_and_changes_nothing_else(db):
    above = piece(db)
    phase, steps = run(db, parent=above)
    _start(db, steps["Estimate"])

    found = _read(db, steps["Estimate"])

    assert found.pop("asked") == _whole(
        above, run_goal={"node_id": phase.id, "requirements_revision": 1, "intent": RUN_GOAL}, how_to_read=HOW,
    )
    row = service._plan_row(db, above.plan_id)
    plain = node_detail(db, row, steps["Estimate"], actor=_actor(AUTHOR), clock=found["as_of"])
    assert found.keys() == plain.keys()
    assert found["acceptance_criteria"] == plain["acceptance_criteria"] == "The estimate adds up"


def test_a_worker_reading_the_task_it_was_handed_gets_it_too(db):
    above = piece(db)
    _phase, steps = run(db, parent=above, goal=None)
    attach(db, steps["Estimate"], "helper")

    assert _read(db, steps["Estimate"], reader="helper", owner=AUTHOR)["asked"] == _whole(above)


def test_a_worker_reading_its_own_task_gets_the_piece_its_sender_holds(db):
    above = piece(db)
    _phase, steps = run(db, parent=above, goal=None)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")
    _start(db, own, "helper")

    assert _read(db, own, reader="helper")["asked"] == _whole(above)


def test_a_whole_piece_shows_only_its_own_row(db):
    own = task(db, intent=GOAL)
    _start(db, own)

    assert "asked" not in _read(db, own)


def test_a_task_the_reader_does_not_have_in_hand_stays_as_it_was(db):
    above = piece(db)
    _phase, steps = run(db, parent=above)
    attach(db, steps["Estimate"], "helper")

    assert "asked" not in _read(db, steps["Review"])  # its own plan, not started
    assert "asked" not in _read(db, steps["Estimate"])  # with its worker
    assert "asked" not in _read(db, steps["Review"], reader="helper", owner=AUTHOR)  # its sender's, not handed
    assert "asked" not in _read(db, above.id)


def test_a_reviewer_whose_findings_are_posted_in_public_is_not_told(db):
    above = piece(db)
    _phase, steps = run(db, parent=above, steps=PUBLIC)
    attach(db, steps["Review"], "reviewer")
    own = task(db, owner="reviewer")
    _start(db, own, "reviewer")

    assert "asked" not in _read(db, steps["Review"], reader="reviewer", owner=AUTHOR)
    assert "asked" not in _read(db, own, reader="reviewer")


def test_a_list_too_long_to_carry_names_the_read_that_returns_it(db):
    above = piece(db, done="Leave out late customers. " * 200)
    _phase, steps = run(db, parent=above, goal=None)
    _start(db, steps["Estimate"])

    found = _read(db, steps["Estimate"])["asked"]

    assert f"plan_read(node_id='{above.id}')" in found["cut"]
    assert found["applies_to_your_work"] == APPLIES_CUT
    assert "acceptance_criteria" not in found


def test_a_lookup_that_fails_leaves_the_read_as_it_was(db, monkeypatch):
    from plans import asked

    above = piece(db)
    _phase, steps = run(db, parent=above)
    _start(db, steps["Estimate"])
    monkeypatch.setattr(asked, "resolve", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no")))

    found = _read(db, steps["Estimate"])

    assert found["id"] == steps["Estimate"] and "asked" not in found


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [AUTHOR, "helper"])
async def test_the_tool_itself_returns_it(db, monkeypatch, reader):
    above = piece(db)
    _phase, steps = run(db, parent=above, goal=None)
    where = {"node_id": steps["Estimate"]}
    if reader == AUTHOR:
        _start(db, steps["Estimate"])
    else:
        attach(db, steps["Estimate"], reader)
        where["thread_id"] = AUTHOR
    tools = _tool_env(db, monkeypatch)
    monkeypatch.setattr(
        tools, "_require_context", lambda _kwargs: (reader, {"user_id": "user-1", "project_id": "project-1"}),
    )

    found = json.loads(await tools.PlanReadTool().execute(**where))

    assert found["asked"] == _whole(above)
    assert found["id"] == steps["Estimate"] and found["acceptance_criteria"] == "The estimate adds up"
