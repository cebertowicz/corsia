"""A workflow run that holds no goal shows the goal of the piece of work it sits under.

The shipped one-off workflow asks for the goal on the plain phase that holds the work, not
on the run. Its steps point at the run, so every reader of a goal has to go on past it.
"""

from __future__ import annotations

import json

import pytest

from plans import asked, intent_creation, operator_intent, operator_projection, service
from plans.boundary import PlanActor
from plans.current import read_checkpoint_status, read_current_status
from tests.asked_helpers import (
    DONE, GOAL, PUBLIC, RUN_GOAL, STEPS, asked_lines, attach, helper_text, message, piece, run, task,
)
from tests.child_parent_notice_helpers import db
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_change_notice import edit, told
from tests.test_asked_status import start, status

__all__ = ["db"]

NESTED = [{
    "id": "part", "title": "Part", "workflow": "inner", "version": "v1", "difficulty": "routine", "steps": STEPS,
}]
READING = (
    "intent", "canonical_intent", "intent_is_person_comment", "intent_parent_title", "intent_owner_name",
    "intent_run_title",
)


def screen(db, node_id: str, owner: str = AUTHOR) -> dict:
    """The node as the plan screen gets it."""
    envelope = operator_projection.read_thread(owner, actor=PlanActor(None, "user-1", None, kind="user"), db=db)
    return next(node for plan in envelope["plans"] for node in plan["nodes"] if node["id"] == node_id)


def plan_read(db, node_id: str, *, reader: str = AUTHOR, owner: str = AUTHOR) -> dict:
    """What ``reader``'s plan_read of one node returns."""
    return read_current_status(
        actor=PlanActor(reader, "user-1", "project-1"), node_id=node_id,
        thread_id=None if reader == owner else owner, db=db,
    )


def reading(found: dict) -> dict:
    return {key: found[key] for key in READING if key in found}


def none_shown(phase, *, run_title: str | None = "Estimate run") -> dict:
    """The goal fields of a step whose run holds no goal, as they were before."""
    return {
        "intent": None, "canonical_intent": {"node_id": phase.id, "title": "Estimate run", "intent": None},
        "intent_is_person_comment": False, "intent_parent_title": None, "intent_owner_name": None,
        "intent_run_title": run_title,
    }


# --- shown ---


@pytest.mark.parametrize("which", ["step", "run", "nested step", "nested run"])
def test_the_screen_and_plan_read_show_the_pieces_goal(db, which):
    whole = piece(db)
    phase, steps = run(db, parent=whole, goal=None, steps=NESTED if which.startswith("nested") else STEPS)
    node_id = {
        "step": steps.get("Estimate"), "run": phase.id, "nested step": steps.get("Estimate"),
        "nested run": steps.get("Part"),
    }[which]

    assert screen(db, node_id)["intent"] == GOAL
    found = plan_read(db, node_id)
    assert found["intent"] == GOAL
    assert found["canonical_intent"] == {"node_id": whole.id, "title": whole.title, "intent": GOAL}


def test_a_helper_handed_the_step_is_shown_it_on_its_own_task(db):
    _phase, steps = run(db, parent=piece(db), goal=None)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper", intent_node_id=intent_creation.canonical(db, steps["Estimate"])["id"])

    for found in (screen(db, own, "helper"), plan_read(db, own, reader="helper", owner="helper")):
        assert (found["intent"], found["intent_parent_title"]) == (GOAL, "Estimate")


def test_the_nearest_plain_phase_gives_its_own_goal_or_the_one_it_inherits(db):
    outer = piece(db)
    plan = service.ensure_plan("thread", AUTHOR, db=db)
    inner = service.add_node(
        plan.id, kind="phase", title="Staffing", acceptance_criteria="Staffed", intent="Know who works Sundays.",
        parent_id=outer.id, db=db,
    )
    heir = service.add_node(
        plan.id, kind="phase", title="Later", acceptance_criteria="Later", intent_node_id=outer.id,
        parent_id=inner.id, db=db,
    )
    _phase, near = run(db, parent=inner, goal=None)
    _phase, far = run(db, parent=heir, goal=None)

    assert plan_read(db, near["Estimate"])["intent"] == screen(db, near["Estimate"])["intent"] == "Know who works Sundays."
    assert plan_read(db, far["Estimate"])["intent"] == screen(db, far["Estimate"])["intent"] == GOAL


def test_an_archived_step_keeps_showing_it(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, goal=None)
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET archived_at='2026-01-01' WHERE id=?", (steps["Estimate"],))
    db.commit()

    assert plan_read(db, steps["Estimate"])["canonical_intent"]["intent"] == GOAL


# --- as before ---


@pytest.mark.parametrize("which", ["step", "run"])
def test_a_run_with_its_own_goal_reads_as_before(db, which):
    phase, steps = run(db, parent=piece(db))
    node_id = phase.id if which == "run" else steps["Estimate"]

    assert screen(db, node_id)["intent"] == RUN_GOAL
    found = plan_read(db, node_id)
    assert found["intent"] == RUN_GOAL
    assert found.get("canonical_intent") == (
        None if which == "run" else {"node_id": phase.id, "title": "Estimate run", "intent": RUN_GOAL})


@pytest.mark.parametrize("above", ["nothing", "a phase with no goal"])
def test_with_no_goal_above_it_reads_as_before(db, above):
    whole = None
    if above != "nothing":
        plan = service.ensure_plan("thread", AUTHOR, db=db)
        whole = service.add_node(plan.id, kind="phase", title="Shop", acceptance_criteria="Open", db=db)
    phase, steps = run(db, parent=whole, goal=None)

    assert screen(db, steps["Estimate"])["intent"] is None
    assert reading(plan_read(db, steps["Estimate"])) == none_shown(phase)
    assert plan_read(db, phase.id)["intent"] is None and "canonical_intent" not in plan_read(db, phase.id)


def _public_review(db):
    """A run with no goal whose review names a settle script, handed to ``reviewer``."""
    whole = piece(db)
    phase, steps = run(db, parent=whole, goal=None, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    return whole, phase, steps


def test_a_settle_script_step_reads_as_before(db):
    whole, phase, steps = _public_review(db)

    assert screen(db, steps["Review"])["intent"] is None
    for reader in (AUTHOR, "reviewer"):
        assert reading(plan_read(db, steps["Review"], reader=reader)) == none_shown(phase)
    assert screen(db, steps["Estimate"])["intent"] == GOAL  # only that step


def test_what_is_handed_on_from_under_a_settle_script_step_reads_as_before(db):
    _whole, _phase, _steps = _public_review(db)
    own = db.execute(
        "SELECT n.id FROM plan_nodes n JOIN plans p ON p.id=n.plan_id WHERE p.owner_id='reviewer'").fetchone()["id"]
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='active' WHERE id=?", (own,))
    part = task(db, owner="reviewer", intent_node_id=intent_creation.canonical(db, own)["id"], spawn_kind="delegated")
    service.transition_node(part, "active", db=db)
    attach(db, part, "deeper", sender="reviewer")
    deepest = task(db, owner="deeper", intent_node_id=intent_creation.canonical(db, part)["id"])

    for node_id, owner in ((own, "reviewer"), (part, "reviewer"), (deepest, "deeper")):
        assert screen(db, node_id, owner)["intent"] is None
        found = plan_read(db, node_id, reader=owner, owner=owner)
        assert found["intent"] is None and found["canonical_intent"]["intent"] is None


def test_the_public_reviewers_read_of_another_step_reads_as_before_and_a_workers_does_not(db):
    whole, phase, steps = _public_review(db)
    thread(db, "worker")

    assert reading(plan_read(db, steps["Estimate"], reader="reviewer")) == none_shown(phase)
    found = plan_read(db, phase.id, reader="reviewer")
    assert found["intent"] is None and "canonical_intent" not in found
    assert plan_read(db, steps["Estimate"], reader="worker")["intent"] == GOAL
    assert plan_read(db, steps["Estimate"])["intent"] == GOAL  # its author's own plan
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET archived_at='2026-01-01' WHERE id=?", (steps["Estimate"],))
    db.commit()
    assert plan_read(db, steps["Estimate"], reader="reviewer")["canonical_intent"]["intent"] is None


def test_the_public_reviewers_whole_reply_changes_in_nothing(db, monkeypatch):
    """The reply is the one built with the rule taken out, byte for byte."""
    _whole, _phase, steps = _public_review(db)
    monkeypatch.setattr(service, "_now", lambda: "2026-12-24T00:00:00+00:00")
    found = json.dumps(plan_read(db, steps["Estimate"], reader="reviewer"), sort_keys=True)

    real = operator_intent.read
    monkeypatch.setattr(intent_creation, "shown_past_run", lambda *_a, **_k: False)
    monkeypatch.setattr(operator_intent, "read", lambda ids, *, db, past_run=True: real(ids, db=db, past_run=False))
    assert found == json.dumps(plan_read(db, steps["Estimate"], reader="reviewer"), sort_keys=True)


def _finished_review(db, whole):
    """``whole``'s first run, its public review accepted and ``reviewer`` free for other work."""
    _phase, steps = run(db, parent=whole, goal=None, steps=PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (steps["Review"],))
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE plan_id IN "
                   "(SELECT id FROM plans WHERE owner_id='reviewer')")
    db.commit()
    return steps


def _own_reading(db, step: str, owner: str) -> dict:
    """What ``owner``, handed ``step``, reads on its own task for it."""
    own = task(db, owner=owner, intent_node_id=intent_creation.canonical(db, step)["id"])
    return plan_read(db, own, reader=owner, owner=owner)


@pytest.mark.parametrize("where", ["the same run", "another run of the piece"])
def test_a_finished_public_reviewers_own_task_for_the_same_piece_reads_as_before(db, where):
    whole = piece(db)
    steps = _finished_review(db, whole)
    if where != "the same run":
        _phase, steps = run(db, parent=whole, goal=None)
    attach(db, steps["Estimate"], "reviewer")

    found = _own_reading(db, steps["Estimate"], "reviewer")
    assert found["intent"] is None and found["canonical_intent"]["intent"] is None


def test_a_helper_of_a_finished_public_reviewer_reads_its_own_task_as_before(db):
    steps = _finished_review(db, piece(db))
    attach(db, steps["Estimate"], "reviewer")
    part = task(db, owner="reviewer", intent_node_id=intent_creation.canonical(db, steps["Estimate"])["id"],
                spawn_kind="delegated")
    service.transition_node(part, "active", db=db)
    attach(db, part, "deeper", sender="reviewer")

    found = _own_reading(db, part, "deeper")
    assert found["intent"] is None and found["canonical_intent"]["intent"] is None


def test_a_finished_public_reviewer_is_shown_a_different_pieces_goal(db):
    _finished_review(db, piece(db))
    _phase, other = run(db, parent=piece(db, title="Another piece"), goal=None)
    attach(db, other["Estimate"], "reviewer")

    assert _own_reading(db, other["Estimate"], "reviewer")["intent"] == GOAL


def test_the_author_of_a_reviewed_piece_is_shown_its_goal(db):
    steps = _finished_review(db, piece(db))

    assert plan_read(db, steps["Estimate"])["intent"] == screen(db, steps["Estimate"])["intent"] == GOAL


@pytest.mark.parametrize("reader", ["worker", AUTHOR])
def test_a_failed_lookup_shows_an_agent_the_reading_as_before(db, monkeypatch, caplog, reader):
    phase, steps = run(db, parent=piece(db), goal=None)
    thread(db, "worker")

    def boom(*_a, **_k):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(asked, "may_tell", boom)
    assert reading(plan_read(db, steps["Estimate"], reader=reader)) == none_shown(phase)
    assert len([record for record in caplog.records if "could not be read" in record.getMessage()]) == 1


# --- what travels with the work says it once ---


def test_a_hand_over_a_status_and_a_notice_carry_no_second_goal(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, goal=None)

    assert message(db, steps["Estimate"]) == helper_text(
        steps["Estimate"], "Estimate", asked_lines(whole), whole=whole.title)
    attach(db, steps["Estimate"], "helper")
    start(db, steps["Review"])
    edited = edit(db, whole.id, intent=GOAL + " Staff costs included.")
    for block in (status(db)["asked"], status(db, "helper")["asked"], told(db, "helper")[1]["intent_revision"]):
        assert (block["intent"], block["acceptance_criteria"]) == (edited.intent, DONE)
        assert "run_goal" not in block and "how_to_read" not in block


# --- whose goal it is ---


def test_the_owner_of_a_goal_shown_past_the_run_is_named(db):
    """So an agent that may not read that owner's words does not get them on the step below."""
    thread(db, "elsewhere")
    source = piece(db, "elsewhere", goal="A goal another chat wrote.")
    plan = service.ensure_plan("thread", AUTHOR, db=db)
    whole = service.add_node(
        plan.id, kind="phase", title="Sunday opening", acceptance_criteria=DONE, intent_node_id=source.id, db=db)
    _phase, steps = run(db, parent=whole, goal=None)

    assert operator_intent.read([steps["Estimate"]], db=db)[steps["Estimate"]]["intent"] == "A goal another chat wrote."
    assert operator_intent.owners([steps["Estimate"]], db=db)[steps["Estimate"]] == {
        ("thread", AUTHOR), ("thread", "elsewhere")}


# --- cost ---


def test_the_batch_is_one_read_and_scans_no_plan(db):
    _phase, steps = run(db, parent=piece(db), goal=None, steps=PUBLIC)
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    found = operator_intent.read([steps["Estimate"], steps["Review"]], db=db)
    db.set_trace_callback(None)

    assert len(statements) == 1
    assert (found[steps["Estimate"]]["intent"], found[steps["Review"]]["intent"]) == (GOAL, None)
    plan = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {statements[0]}")]
    tables = ("n", "p", "run", "e", "source", "selected", "parent", "owner", "source_plan")
    assert not [line for line in plan if line in {f"SCAN {name}" for name in tables}], plan


def test_a_status_reads_no_goal_and_one_nodes_read_reads_its_own(db, monkeypatch):
    _phase, steps = run(db, parent=piece(db), goal=None)
    asked_for: list[list[str]] = []
    real = operator_intent.read
    monkeypatch.setattr(operator_intent, "read", lambda ids, **kwargs: (asked_for.append(ids), real(ids, **kwargs))[1])

    actor = PlanActor(AUTHOR, "user-1", "project-1")
    for found in (read_checkpoint_status(actor=actor, db=db), read_current_status(actor=actor, db=db)):
        assert "Estimate" in json.dumps(found) and GOAL not in json.dumps(found)
    assert asked_for == []

    assert plan_read(db, steps["Estimate"])["intent"] == GOAL
    assert asked_for == [[steps["Estimate"]]]

    assert screen(db, steps["Estimate"])["intent"] == GOAL
    assert len(asked_for) == 2 and len(asked_for[1]) == 4  # the phase, the run and its two steps in one read
