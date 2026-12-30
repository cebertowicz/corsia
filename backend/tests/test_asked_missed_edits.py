"""An edit made while a step is held, or a plan is paused, is told once, at its latest revision, on the resume.

Holds, pauses and their ends go through the plan boundary, edits through the one writer of
a task's requirements, and what a worker reads is what a Turn claims from its input queue.
"""

from __future__ import annotations

import json
import logging

import pytest

from infra.thread_inputs import start_idle_turn
from plans import holds, service
from tests.asked_helpers import GOAL, PUBLIC, RUN_GOAL, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.doc_feedback_helpers import seed_document
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, act, harvest, submit
from tests.test_asked_change_notice import DIFFER, HOW, NEW_GOAL, edit, line, notices, shop

__all__ = ["db"]

STOPS = ["hold", "owner", "own"]


def _plan_move(db, thread_id: str, operation: str) -> None:
    plan = service.ensure_plan("thread", thread_id, db=db)
    result = act(db, plan.id, operation, None, user=True, expected_revision=plan.revision)
    assert isinstance(result, dict), result
    db.commit()


def hold(db, step: str) -> str:
    """Block a handed-out step on the person's answer; the hold's id."""
    count = db.execute("SELECT COUNT(*) AS n FROM plan_node_holds").fetchone()["n"]
    ask = seed_document(db, AUTHOR, name=f"ask-{count}.md")
    result = act(
        db, service.get_node(step, db=db).plan_id, "block_node", step, owner_kind="user",
        reason_key="needs_answer", reason="Which week counts?", ask_artifact_id=ask,
    )
    assert isinstance(result, dict), result
    db.commit()
    return db.execute(
        "SELECT id FROM plan_node_holds WHERE node_id=? AND kind='blocked' AND cleared_at IS NULL", (step,),
    ).fetchone()["id"]


def free(db, step: str, hold_id: str) -> None:
    result = act(db, service.get_node(step, db=db).plan_id, "resolve_blocker", step, hold_id=hold_id)
    assert isinstance(result, dict), result
    db.commit()


def stop(db, how: str, step: str, worker: str = "helper"):
    """Stop the step as ``how`` says; the call that ends the stop."""
    if how == "hold":
        hold_id = hold(db, step)
        return lambda: free(db, step, hold_id)
    stopped = AUTHOR if how == "owner" else worker
    _plan_move(db, stopped, "pause")
    return lambda: _plan_move(db, stopped, "resume")


def claim(db, worker: str = "helper") -> list[str]:
    """What an idle worker's next Turn reads of its change notices; the Turn then ends, its input read."""
    count = db.execute("SELECT COUNT(*) AS n FROM active_turns").fetchone()["n"]
    got = start_idle_turn(worker, turn_id=f"turn-{count}", boot_epoch="boot", started_at="t", db=db)
    ids = [item.message_id for item in getattr(got, "items", None) or ()]
    for message_id in ids:
        db.execute("UPDATE messages SET delivery_state='delivered' WHERE id=?", (message_id,))
    db.execute("UPDATE active_turns SET status='completed' WHERE thread_id=?", (worker,))
    db.commit()
    return [row["content"] for row in notices(db, worker) if row["id"] in ids]


def facts(content: str) -> dict:
    return json.loads(content.split("\n", 1)[1])["intent_revision"]


def only(db, worker: str = "helper") -> dict:
    """The one change notice the worker's next Turn reads."""
    (content,) = claim(db, worker)
    assert claim(db, worker) == []
    return facts(content)


# Told once, the latest


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_an_edit_made_during_the_stop_is_told_on_the_resume(db, how, edited):
    whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    resume = stop(db, how, steps["Estimate"])
    edit(db, node_id, intent="Changed while stopped.")

    resume()

    told = only(db)
    assert (told["node_id"], told["requirements_revision"]) == (node_id, 2)
    assert told["intent"] == "Changed while stopped."


def test_the_notice_after_a_hold_is_the_ordinary_one(db):
    whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, "hold", steps["Estimate"])
    edit(db, whole.id, intent=NEW_GOAL)
    assert notices(db, "helper") == []

    resume()

    (row,) = notices(db, "helper")
    assert row["content"].split("\n", 1)[0] == line("Sunday opening", 2)
    assert facts(row["content"]) == {
        "node_id": whole.id, "title": "Sunday opening", "requirements_revision": 2,
        "intent": NEW_GOAL, "acceptance_criteria": whole.acceptance_criteria,
        "run_goal": {"node_id": phase.id, "requirements_revision": 1, "intent": RUN_GOAL},
        "how_to_read": HOW, "if_revisions_differ": DIFFER,
    }
    condition = json.loads(row["continuation_condition"])
    assert condition["subject_id"] == whole.id
    assert condition["details"] == {
        "plan_id": whole.plan_id, "delegated_step_id": steps["Estimate"], "delegated_worker": "helper",
    }


@pytest.mark.parametrize("how", STOPS)
def test_two_edits_during_the_stop_are_told_as_the_second(db, how):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, how, steps["Estimate"])
    edit(db, whole.id, intent="The first change.")
    edit(db, whole.id, intent="The second change.")

    resume()

    assert only(db)["intent"] == "The second change."


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("claimed", [False, True])
def test_an_edit_before_the_stop_and_one_during_it_are_told_as_the_second(db, how, claimed):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    edit(db, whole.id, intent="Queued before.")
    resume = stop(db, how, steps["Estimate"])
    edit(db, whole.id, intent="Changed during.")
    if claimed:
        assert claim(db) == []

    resume()

    assert only(db)["intent"] == "Changed during."


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("times", [1, 2, 3])
def test_a_notice_cancelled_during_the_stop_is_told_after_it_however_often_that_happens(db, how, times):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    edit(db, whole.id, intent=NEW_GOAL)
    for _ in range(times):
        resume = stop(db, how, steps["Estimate"])
        assert claim(db) == []
        resume()

    assert only(db)["intent"] == NEW_GOAL
    assert [row["delivery_state"] for row in notices(db, "helper")] == ["cancelled"] * times + ["delivered"]


@pytest.mark.parametrize("how", STOPS)
def test_a_notice_still_waiting_when_the_stop_ends_is_not_doubled(db, how):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    edit(db, whole.id, intent=NEW_GOAL)

    stop(db, how, steps["Estimate"])()

    assert len(notices(db, "helper")) == 1
    assert only(db)["intent"] == NEW_GOAL


def test_nothing_is_told_until_the_last_hold_on_the_step_ends(db):
    whole, _phase, steps = shop(db)
    step = steps["Estimate"]
    attach(db, step, "helper")
    blocked = hold(db, step)
    node = service.get_node(step, db=db)
    holds.pause(step, "Not now", expected_revision=node.revision, actor_id="user-1", provenance="test", db=db)
    edit(db, whole.id, intent=NEW_GOAL)

    free(db, step, blocked)
    assert notices(db, "helper") == []
    (left,) = holds.active_holds(step, db=db)
    holds.clear(
        step, left["id"], expected_kind="paused", expected_revision=service.get_node(step, db=db).revision,
        actor_id="user-1", provenance="test", db=db,
    )
    db.commit()

    assert only(db)["intent"] == NEW_GOAL


@pytest.mark.parametrize("claimed", [False, True])
def test_a_question_asked_again_in_other_words_is_not_the_end_of_the_stop(db, claimed):
    whole, _phase, steps = shop(db)
    step = steps["Estimate"]
    attach(db, step, "helper")
    ask = seed_document(db, AUTHOR, name="ask.md")

    def question(reason: str) -> None:
        result = act(
            db, whole.plan_id, "block_node", step, owner_kind="user", reason_key="needs_answer",
            reason=reason, ask_artifact_id=ask,
        )
        assert isinstance(result, dict), result
        db.commit()

    question("Which week counts?")
    edit(db, whole.id, intent=NEW_GOAL)
    question("Which month counts?")
    if claimed:
        assert claim(db) == []
    (left,) = holds.active_holds(step, db=db)

    free(db, step, left["id"])

    assert only(db)["intent"] == NEW_GOAL


def test_a_held_step_that_is_closed_instead_of_resuming_sends_nothing(db):
    whole = task(db, intent=GOAL)
    attach(db, whole, "helper")
    hold(db, whole)
    edit(db, whole, intent=NEW_GOAL)

    service.transition_node(whole, "closed", actor_id=AUTHOR, db=db)
    db.commit()

    assert holds.active_holds(whole, db=db) == []
    assert notices(db, "helper") == []


def test_a_hold_that_ends_under_a_paused_plan_is_told_when_the_plan_resumes(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    held = hold(db, steps["Estimate"])
    _plan_move(db, "helper", "pause")
    edit(db, whole.id, intent=NEW_GOAL)

    free(db, steps["Estimate"], held)
    assert notices(db, "helper") == []
    _plan_move(db, "helper", "resume")

    assert only(db)["intent"] == NEW_GOAL


def test_the_owners_resume_tells_a_helper_and_its_helper_once_each(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    part = task(db, owner="helper")
    attach(db, part, "second", sender="helper")
    _plan_move(db, AUTHOR, "pause")
    edit(db, whole.id, intent=NEW_GOAL)
    assert notices(db, "helper") == notices(db, "second") == []

    _plan_move(db, AUTHOR, "resume")

    assert [len(notices(db, name)) for name in ("helper", "second")] == [1, 1]
    assert only(db)["intent"] == only(db, "second")["intent"] == NEW_GOAL
    condition = json.loads(notices(db, "second")[0]["continuation_condition"])
    assert condition["details"]["delegated_step_id"] == part


# Nothing to tell


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("case", [
    "no edit", "before the worker", "by the worker", "already read", "title only", "other piece",
])
def test_a_resume_with_nothing_missed_sends_nothing(db, how, case):
    whole, _phase, steps = shop(db)
    if case == "before the worker":
        edit(db, whole.id, intent=NEW_GOAL)
    attach(db, steps["Estimate"], "helper")
    if case == "already read":
        edit(db, whole.id, intent=NEW_GOAL)
        assert len(claim(db)) == 1
    before = len(notices(db, "helper"))
    resume = stop(db, how, steps["Estimate"])
    if case == "by the worker":
        edit(db, whole.id, actor="helper", intent=NEW_GOAL)
    if case == "title only":
        edit(db, whole.id, title="Opening on Sundays")
    if case == "other piece":
        edit(db, piece(db, title="Winter hours", goal="Set them.", done="Set").id, intent="Set them all.")

    resume()

    assert len(notices(db, "helper")) == before


def test_a_title_edit_after_the_worker_took_the_step_does_not_make_an_old_edit_new(db):
    whole, _phase, steps = shop(db)
    edit(db, whole.id, intent=NEW_GOAL)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, "hold", steps["Estimate"])
    edit(db, whole.id, title="Opening on Sundays")

    resume()

    assert notices(db, "helper") == []


@pytest.mark.parametrize("how", ["owner", "own"])
@pytest.mark.parametrize("ended", ["in review", "finished"])
def test_a_worker_whose_step_is_in_review_or_finished_is_sent_nothing(db, how, ended):
    whole = task(db, intent=GOAL)
    service.transition_node(whole, "active", db=db)
    attach(db, whole, "helper")
    submit(db, "helper")
    harvest(db)
    if ended == "finished":
        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (whole,))
        db.commit()
    resume = stop(db, how, whole)
    if ended == "in review":
        edit(db, whole, intent=NEW_GOAL)

    resume()

    assert notices(db, "helper") == []


# Work its owner is judging


def returned(db, step: str, worker: str = "helper") -> None:
    attach(db, step, worker)
    submit(db, worker)
    assert step in harvest(db)
    db.commit()
    claim(db, AUTHOR)


@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_an_edit_during_the_owners_pause_reaches_it_while_it_judges_a_return(db, edited):
    whole, phase, steps = shop(db)
    returned(db, steps["Estimate"])
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    resume = stop(db, "owner", steps["Estimate"])
    edit(db, node_id, actor="user:user-1", intent="Changed while stopped.")

    resume()

    told = only(db, AUTHOR)
    assert (told["node_id"], told["requirements_revision"]) == (node_id, 2)
    assert notices(db, "helper") == []


def test_an_owner_judging_a_return_is_not_told_its_own_edit_or_an_earlier_one(db):
    whole, phase, steps = shop(db)
    edit(db, phase.id, actor="user:user-1", intent="Changed before the return.")
    returned(db, steps["Estimate"])
    before = len(notices(db, AUTHOR))
    resume = stop(db, "owner", steps["Estimate"])
    edit(db, whole.id, intent=NEW_GOAL)

    resume()

    assert len(notices(db, AUTHOR)) == before


# A reviewer whose findings are posted in public


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_a_public_reviewer_and_its_helper_are_sent_nothing_on_the_resume(db, how, edited):
    whole, phase, steps = shop(db, PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")
    attach(db, task(db, owner="reviewer"), "second", sender="reviewer")
    resume = stop(db, how, steps["Review"], "reviewer")
    # The step's own edit during a pause of the reviewer's plan alone is still sent as it was.
    sent = 1 if (how, edited) == ("own", "step") else 0
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Review"]}[edited]
    edit(db, node_id, intent="Changed while stopped.")
    claim(db, "reviewer")

    resume()

    assert len(notices(db, "reviewer")) == sent
    assert notices(db, "second") == []


# The run's goal edited to say what the task's says


@pytest.mark.parametrize("how", [None, *STOPS])
def test_a_worker_is_told_when_the_runs_goal_is_edited_to_the_tasks(db, how):
    _whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, how, steps["Estimate"]) if how else (lambda: None)

    edit(db, phase.id, intent=GOAL)
    resume()

    assert only(db) == {
        "node_id": phase.id, "title": "Estimate run", "requirements_revision": 2,
        "intent": GOAL, "acceptance_criteria": "The run is done", "if_revisions_differ": DIFFER,
    }


def test_a_public_reviewer_is_not_told_when_the_runs_goal_is_edited_to_the_tasks(db):
    _whole, phase, steps = shop(db, PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")

    edit(db, phase.id, intent=GOAL)

    assert notices(db, "reviewer") == []


# A lookup that fails


@pytest.mark.parametrize("how", STOPS)
def test_a_failed_lookup_is_logged_once_and_the_resume_stands(db, how, monkeypatch, caplog):
    from plans import asked

    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, how, steps["Estimate"])
    monkeypatch.setattr(asked, "resolve", _boom)
    caplog.set_level(logging.WARNING, logger="plans.asked")

    resume()

    assert holds.active_holds(steps["Estimate"], db=db) == []
    assert {row["state"] for row in db.execute("SELECT state FROM plans").fetchall()} == {"active"}
    assert notices(db, "helper") == []
    assert len([record for record in caplog.records if record.name == "plans.asked"]) == 1
    assert whole.requirements_revision == 1


def test_a_plan_resumes_when_its_steps_cannot_be_read(db, monkeypatch, caplog):
    from plans import plan_wake_missed

    _whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, "own", steps["Estimate"])
    monkeypatch.setattr(plan_wake_missed, "_steps", _boom)

    resume()

    assert service.ensure_plan("thread", "helper", db=db).state == "active"
    assert len([record for record in caplog.records if record.name == "plans.asked"]) == 1


def _boom(*_args, **_kwargs):
    raise RuntimeError("the lookup failed")


# Moving old holds in a schema step is nobody's news


def test_a_hold_a_schema_step_converts_tells_nobody(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    held = hold(db, steps["Estimate"])
    edit(db, whole.id, intent=NEW_GOAL)

    holds.clear_write(
        steps["Estimate"], held, expected_kind="blocked", actor_id=None, provenance="migration.1_to_2", db=db,
    )

    assert notices(db, "helper") == []


def test_a_plan_a_schema_step_resumes_tells_nobody(db):
    from plans import lifecycle

    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    _plan_move(db, AUTHOR, "pause")
    edit(db, whole.id, intent=NEW_GOAL)

    paused = service.ensure_plan("thread", AUTHOR, db=db)
    lifecycle.transition(
        paused.id, "active", expected_revision=paused.revision,
        actor_id=None, provenance="migration.1_to_2", db=db,
    )

    assert notices(db, "helper") == []


# What it costs


def test_the_question_scans_neither_the_plan_table_nor_its_events(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    resume = stop(db, "owner", steps["Estimate"])
    edit(db, whole.id, intent=NEW_GOAL)
    seen: list[str] = []
    db.set_trace_callback(seen.append)
    resume()
    db.set_trace_callback(None)

    asked = [sql for sql in seen if sql.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert any("node_restated" in sql for sql in asked)
    for sql in asked:
        if "node_restated" not in sql and "intent_revised" not in sql:
            continue
        details = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")]
        assert not [detail for detail in details if detail.startswith("SCAN")], (sql, details)
