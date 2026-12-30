"""An edited goal or done-when list reaches everyone working under the task, once, at its latest revision.

The edits go through the one writer of a task's requirements, and what a thread reads is
its own input queue, or what a Turn claims from it.
"""

from __future__ import annotations

import json

import pytest

from infra.thread_inputs import claim_safe_boundary, start_idle_turn
from plans import delegation_harvest, mutations, review_evidence, service, wake_currency
from tests.asked_helpers import DONE, GOAL, PUBLIC, RUN_GOAL, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, act, harvest, submit, thread, wakes

__all__ = ["db"]

PERSON = "user:user-1"
NEW_GOAL = "Tell the owner whether opening on Sundays pays, staff costs included."
NEW_DONE = "A monthly estimate with the working shown."
DIFFER = "If you have seen this task at another requirements_revision, the highest one is current."
HOW = (
    "intent and acceptance_criteria are the task's and current: they win where run_goal conflicts. "
    "A condition only in run_goal still applies; name it in your result."
)
LONG = "Count every till by hand. " * 700
TURN = "turn-running"


def edit(db, node_id: str, *, actor: str = AUTHOR, **changes):
    node = mutations.edit_node(
        node_id, expected_revision=service.get_node(node_id, db=db).revision, actor_id=actor, db=db, **changes,
    )
    db.commit()
    return node


def notices(db, thread_id: str) -> list:
    return db.execute(
        "SELECT * FROM messages WHERE thread_id=? AND id LIKE 'plan-wake:intent_revised:%' ORDER BY rowid",
        (thread_id,),
    ).fetchall()


def told(db, thread_id: str) -> tuple[str, dict]:
    """The one change notice a thread was sent: its line and its facts."""
    (row,) = notices(db, thread_id)
    line, facts = row["content"].split("\n", 1)
    return line, json.loads(facts)


def line(title: str, revision: int) -> str:
    return (
        f"[CORSIA plan] Intent on {title} is now revision {revision}. "
        "Re-check your work against this revision before continuing."
    )


def running(db, thread_id: str) -> None:
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch)"
        " VALUES (?,?,0,'native/model','running','t','boot')", (TURN, thread_id),
    )
    db.commit()


def shop(db, steps=None):
    """The piece, its run, and the run's steps by title."""
    whole = piece(db)
    phase, found = run(db, parent=whole) if steps is None else run(db, parent=whole, steps=steps)
    return whole, phase, found


# Who is told


def test_a_helper_on_a_step_is_told_when_the_task_above_the_run_is_edited(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")

    edit(db, whole.id, acceptance_criteria=NEW_DONE)

    said, facts = told(db, "helper")
    assert said == line("Sunday opening", 2)
    assert facts["intent_revision"] == {
        "node_id": whole.id, "title": "Sunday opening", "requirements_revision": 2,
        "intent": GOAL, "acceptance_criteria": NEW_DONE,
        "run_goal": {"node_id": _phase.id, "requirements_revision": 1, "intent": RUN_GOAL},
        "how_to_read": HOW, "if_revisions_differ": DIFFER,
    }
    assert "asked" not in facts


def test_a_helpers_helper_is_told(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    part = task(db, owner="helper")
    attach(db, part, "second", sender="helper")

    edit(db, whole.id, intent=NEW_GOAL)

    for name in ("helper", "second"):
        _said, facts = told(db, name)
        assert facts["intent_revision"]["node_id"] == whole.id
        assert facts["intent_revision"]["intent"] == NEW_GOAL
    (row,) = notices(db, "second")
    condition = json.loads(row["continuation_condition"])
    assert condition["subject_id"] == whole.id
    assert condition["details"] == {
        "plan_id": service.ensure_plan("thread", "helper", db=db).id,
        "delegated_step_id": part, "delegated_worker": "second",
    }


def test_a_plain_tasks_helpers_helper_is_told(db):
    whole = task(db, intent=GOAL)
    attach(db, whole, "helper")
    attach(db, task(db, owner="helper"), "second", sender="helper")

    edit(db, whole, intent=NEW_GOAL)

    assert told(db, "second")[1]["intent_revision"]["intent"] == NEW_GOAL


def test_an_ordinary_reviewer_is_told(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Review"], "reviewer")

    edit(db, whole.id, intent=NEW_GOAL)

    assert told(db, "reviewer")[1]["intent_revision"]["intent"] == NEW_GOAL


@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("state", ["pending", "active"])
def test_a_worker_on_a_step_is_told_when_the_runs_own_goal_is_edited(db, title, state):
    _whole, phase, steps = shop(db)
    if state == "active":
        service.transition_node(steps[title], "active", db=db)
    attach(db, steps[title], "helper")

    edit(db, phase.id, intent="Estimate Sunday opening. Two pages at most.")

    said, facts = told(db, "helper")
    assert said == line("Estimate run", 2)
    assert facts["intent_revision"] == {
        "node_id": phase.id, "title": "Estimate run", "requirements_revision": 2,
        "intent": "Estimate Sunday opening. Two pages at most.", "acceptance_criteria": "The run is done",
        "if_revisions_differ": DIFFER,
    }


def test_the_agent_holding_an_open_step_is_told_when_the_person_edits_the_task(db):
    whole, _phase, steps = shop(db)
    act(db, whole.plan_id, "start", steps["Estimate"])

    edit(db, whole.id, actor=PERSON, acceptance_criteria=NEW_DONE)

    _said, facts = told(db, AUTHOR)
    assert facts["intent_revision"]["node_id"] == whole.id
    assert facts["intent_revision"]["acceptance_criteria"] == NEW_DONE
    assert facts["next"]["selected"]["id"] == steps["Estimate"]
    assert "asked" not in facts


def test_the_editor_is_not_told(db):
    whole, _phase, steps = shop(db)
    act(db, whole.plan_id, "start", steps["Estimate"])
    attach(db, steps["Review"], "helper")

    edit(db, whole.id, intent=NEW_GOAL)
    assert notices(db, AUTHOR) == []
    edit(db, whole.id, actor="helper", intent=GOAL)

    assert len(notices(db, "helper")) == 1
    assert len(notices(db, AUTHOR)) == 1


def test_an_owner_whose_open_steps_are_all_with_workers_is_not_told(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    attach(db, steps["Review"], "reviewer")

    edit(db, whole.id, actor=PERSON, intent=NEW_GOAL)

    assert notices(db, AUTHOR) == []
    assert len(notices(db, "helper")) == len(notices(db, "reviewer")) == 1


def test_an_owner_judging_a_returned_step_is_told(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    attach(db, steps["Review"], "reviewer")
    submit(db, "helper")
    harvest(db)

    edit(db, whole.id, actor=PERSON, intent=NEW_GOAL)

    assert told(db, AUTHOR)[1]["intent_revision"]["intent"] == NEW_GOAL
    assert notices(db, "helper") == []
    # The change notice is not the worker's news: with that read, the step's selection is still told.
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE id LIKE 'plan-wake:child_returned:%'")
    assert notices(db, AUTHOR)[0]["delivery_state"] == "queued"
    assert not wake_currency.step_news_queued(db, AUTHOR, steps["Estimate"])


def test_a_helper_whose_step_is_finished_is_not_told(db):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (steps["Estimate"],))
    db.commit()

    edit(db, whole.id, intent=NEW_GOAL)

    assert notices(db, "helper") == []


def test_a_worker_under_a_different_piece_of_the_same_plan_is_not_told(db):
    whole, _phase, _steps = shop(db)
    other = piece(db, title="Winter hours", goal="Set the winter hours.", done="Hours are set")
    _run, theirs = run(db, parent=other)
    attach(db, theirs["Estimate"], "elsewhere")

    edit(db, whole.id, intent=NEW_GOAL)

    assert notices(db, "elsewhere") == []


def test_a_worker_whose_piece_is_its_own_task_is_not_told_about_the_phase_above_it(db):
    whole = piece(db)
    attach(db, task(db, parent_id=whole.id, intent="Count them all."), "helper")

    edit(db, whole.id, intent=NEW_GOAL)

    assert notices(db, "helper") == []


# What it carries


def test_an_edited_step_carries_its_own_new_check_and_not_the_pieces(db):
    _whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")

    edit(db, steps["Estimate"], acceptance_criteria="The estimate adds up twice")

    said, facts = told(db, "helper")
    assert said == line("Estimate", 2)
    assert facts["intent_revision"] == {
        "node_id": steps["Estimate"], "title": "Estimate", "requirements_revision": 2, "intent": "",
        "acceptance_criteria": "The estimate adds up twice", "if_revisions_differ": DIFFER,
    }


@pytest.mark.parametrize("edited", ["piece", "step"])
def test_a_list_too_long_to_send_goes_as_its_cut_form_naming_the_thread_to_read(db, edited):
    whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    part = task(db, owner="helper")
    attach(db, part, "second", sender="helper")
    node_id = whole.id if edited == "piece" else steps["Estimate"]

    edit(db, node_id, acceptance_criteria=LONG)

    for name in ("helper", "second") if edited == "piece" else ("helper",):
        fact = told(db, name)[1]["intent_revision"]
        assert set(fact) == {"node_id", "title", "requirements_revision", "cut", "if_revisions_differ"}
        assert f"plan_read(thread_id='{AUTHOR}', node_id='{node_id}')" in fact["cut"]
        assert (phase.id in fact["cut"]) is (edited == "piece")


def test_the_plans_owner_is_sent_a_read_of_its_own_plan(db):
    whole, _phase, steps = shop(db)
    act(db, whole.plan_id, "start", steps["Estimate"])

    edit(db, whole.id, actor=PERSON, acceptance_criteria=LONG)

    assert f"plan_read(node_id='{whole.id}')" in told(db, AUTHOR)[1]["intent_revision"]["cut"]


def test_the_owner_judging_a_returned_task_is_told_that_tasks_own_edit(db):
    whole = task(db, intent=GOAL)
    service.transition_node(whole, "active", db=db)
    attach(db, whole, "helper")
    submit(db, "helper")
    assert whole in harvest(db)

    edit(db, whole, actor=PERSON, acceptance_criteria=NEW_DONE)

    assert told(db, AUTHOR)[1]["intent_revision"]["acceptance_criteria"] == NEW_DONE
    assert notices(db, "helper") == []


# The size of a notice


NOTICE_MAX = 16384


@pytest.mark.parametrize("short_by", [900, 0, -200])
def test_a_finished_notice_never_passes_its_limit(db, short_by):
    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    edit(db, whole.id, acceptance_criteria="x")
    spare = NOTICE_MAX - len(notices(db, "helper")[-1]["content"].encode()) + 1

    edit(db, whole.id, acceptance_criteria="x" * (spare - short_by))

    sent = notices(db, "helper")[-1]["content"]
    assert len(sent.encode()) <= NOTICE_MAX
    assert ("cut" in json.loads(sent.split("\n", 1)[1])["intent_revision"]) is (short_by < 0)


@pytest.mark.parametrize("notice", ["returned", "sent back"])
def test_a_long_list_beside_other_facts_is_cut_before_the_notice_passes_its_limit(db, notice):
    whole = piece(db, done="x" * (NOTICE_MAX - 700))
    _phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    submit(db, "helper")
    harvest(db)
    if notice == "sent back":
        act(db, whole.plan_id, "reject", steps["Estimate"], feedback="Redo the sums. " * 60)

    kind, reader = ("child_returned", AUTHOR) if notice == "returned" else ("revision_requested", "helper")
    (sent,) = wakes(db, kind, reader)
    assert len(sent.encode()) <= NOTICE_MAX
    assert "cut" in json.loads(sent.split("\n", 1)[1])["asked"]


#: The most the short form can add, its line included: 36-character ids, a title of emoji, a run goal elsewhere.
SHORT_FORM_MAX = 713


@pytest.mark.parametrize("notice", ["returned", "sent back"])
def test_a_notice_long_without_the_list_gains_only_the_short_form(db, monkeypatch, notice):
    whole, _phase, steps = shop(db)
    edit(db, steps["Estimate"], acceptance_criteria="c" * NOTICE_MAX)
    attach(db, steps["Estimate"], "helper")
    submit(db, "helper")
    if notice == "returned":
        rows = delegation_harvest.return_rows
        monkeypatch.setattr(delegation_harvest, "return_rows", lambda *args: list(rows(*args)) * 12)
        monkeypatch.setattr(review_evidence, "latest", lambda *_args, **_kwargs: {
            "evidence": "Counted.", "artifact_ids": [f"{index:036}" for index in range(60)]})
    harvest(db)
    if notice == "sent back":
        act(db, whole.plan_id, "reject", steps["Estimate"], feedback="Redo the sums. " * 60)

    kind, reader = ("child_returned", AUTHOR) if notice == "returned" else ("revision_requested", "helper")
    (sent,) = wakes(db, kind, reader)
    head, facts = sent.split("\n", 1)
    facts = json.loads(facts)
    assert "cut" in facts.pop("asked")
    without = f"{head}\n{json.dumps(facts, sort_keys=True)}"
    assert len(without) > NOTICE_MAX
    assert len(sent) - len(without) <= SHORT_FORM_MAX


def test_the_short_form_is_never_longer_than_its_limit():
    from plans.asked import Asked, RunGoal, forms

    def made(size: int) -> int:
        node, chat, revision = "n" * 36, "t" * 36, 10**9
        run_goal = RunGoal(node_id=node, title="Run", requirements_revision=revision, intent="x" * size, plan_thread=chat)
        found = Asked(node_id=node, title="\N{GRINNING FACE}" * 60, requirements_revision=revision,
                      intent="x" * size, acceptance_criteria="x" * size, plan_thread=chat, run_goal=run_goal)
        return len(json.dumps({"asked": forms(found, reader_thread="reader", in_hand=True)[1]}, sort_keys=True))

    assert made(1) == made(NOTICE_MAX) <= SHORT_FORM_MAX


def test_telling_workers_while_a_local_only_project_exists_never_lists_every_project(db):
    whole, _phase, steps = shop(db)
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-2','Other','t','t')")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-2',1)")
    for title in ("Estimate", "Review"):
        attach(db, steps[title], title)
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        edit(db, whole.id, intent=NEW_GOAL)
    finally:
        db.set_trace_callback(None)

    for title in ("Estimate", "Review"):
        assert told(db, title)[1]["intent_revision"]["intent"] == NEW_GOAL
    assert [sql for sql in statements if "FROM projects" in sql and "WHERE" not in sql] == []
    # Only the switch of the project the goal is in is read, never every project's.
    assert every_switch_read(statements) == []


def every_switch_read(statements: list[str]) -> list[str]:
    return [
        sql for sql in statements
        if "FROM project_inference_policies" in sql and "project_id" not in sql.split("WHERE")[-1]
    ]


@pytest.mark.parametrize("local_only", [True, False])
@pytest.mark.parametrize(("reader", "project", "fenced"), [
    ("an agent of the project", "project-1", False),
    ("an agent of another project", "project-2", True),
    ("the CORSIA agent", None, True),
])
def test_a_goal_is_withheld_from_the_same_readers_without_reading_every_project(db, reader, project, fenced, local_only):
    from plans.asked import Reads
    from plans.withheld_projection import project as withheld

    whole = piece(db)
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-2','Other','t','t')")
    for name, off in (("project-1", int(local_only)), ("project-2", 1)):
        db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,?)", (name, off))
    thread(db, "reader")
    db.execute("UPDATE threads SET project_id=? WHERE id='reader'", (project,))
    if project is None:
        db.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id',?,'t')",
                   (json.dumps({"thread_id": "reader"}),))
    db.commit()
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        told_goal = Reads(db).told(GOAL, service._node_row(db, whole.id), "reader")
    finally:
        db.set_trace_callback(None)

    assert told_goal == (withheld(GOAL) if fenced and local_only else GOAL)
    assert every_switch_read(statements) == []


@pytest.mark.parametrize("long", [True, False])
@pytest.mark.parametrize("notice", ["returned", "sent back"])
def test_a_long_notice_leaves_out_the_goal_of_the_other_job_in_hand(db, monkeypatch, notice, long):
    """An owner whose own job, with a goal as long as one can be, is in hand when news of another task comes."""
    from plans import plan_wake

    plan = service.ensure_plan("thread", AUTHOR, db=db)
    job = service.add_node(
        plan.id, kind="task", title="Another job", acceptance_criteria="It is done.", intent="g" * 600, db=db)
    db.commit()
    assert not isinstance(act(db, plan.id, "activate", job.id), str)
    _whole, _phase, steps = shop(db)
    if notice == "returned":
        attach(db, steps["Estimate"], "helper")
        submit(db, "helper")
        if long:
            rows = delegation_harvest.return_rows
            monkeypatch.setattr(delegation_harvest, "return_rows", lambda *args: list(rows(*args)) * 12)
            monkeypatch.setattr(review_evidence, "latest", lambda *_args, **_kwargs: {
                "evidence": "Counted.", "artifact_ids": [f"{index:036}" for index in range(60)]})
        harvest(db)
        (sent,) = wakes(db, "child_returned", AUTHOR)
    else:
        words = "c" * 8100 if long else "Redo the sums."
        edit(db, steps["Estimate"], acceptance_criteria=words)
        plan_wake.notify_revision(db, steps["Estimate"], recipient=AUTHOR, feedback=words)
        sent = wakes(db, "revision_requested", AUTHOR)[-1]

    head, facts = sent.split("\n", 1)
    facts = json.loads(facts)
    assert facts["next"]["selected"]["title"] == "Another job"
    assert ("cut" in facts["asked"], "intent" in facts["next"]["selected"]) == (long, not long)
    if long:
        del facts["asked"]
        assert len(sent) - len(f"{head}\n{json.dumps(facts, sort_keys=True)}") <= SHORT_FORM_MAX


# Two edits, unread


@pytest.mark.parametrize("mid_turn", [False, True])
@pytest.mark.parametrize("edited", ["piece", "run", "step"])
def test_two_unread_edits_reach_a_worker_as_one_notice_the_second(db, mid_turn, edited):
    whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    if mid_turn:
        running(db, "helper")
    node_id = {"piece": whole.id, "run": phase.id, "step": steps["Estimate"]}[edited]
    edit(db, node_id, intent="The first change.")
    edit(db, node_id, intent="The second change.")
    first, second = notices(db, "helper")

    if mid_turn:
        items = claim_safe_boundary("helper", TURN, db=db).items
    else:
        items = start_idle_turn("helper", turn_id="next", boot_epoch="boot", started_at="t", db=db).items

    claimed = [item.message_id for item in items]
    assert second["id"] in claimed and first["id"] not in claimed
    states = {row["id"]: row["delivery_state"] for row in notices(db, "helper")}
    assert states[first["id"]] == "cancelled"
    assert "The second change." in second["content"]


def test_an_edit_of_one_task_leaves_an_unread_notice_about_another_current(db):
    whole, phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    edit(db, whole.id, intent=NEW_GOAL)
    edit(db, whole.id, intent=GOAL)
    edit(db, phase.id, intent="Two pages at most.")

    start_idle_turn("helper", turn_id="next", boot_epoch="boot", started_at="t", db=db)

    assert [row["delivery_state"] == "cancelled" for row in notices(db, "helper")] == [True, False, False]


def test_an_edit_while_the_step_is_in_review_reaches_its_worker_when_it_is_sent_back(db):
    whole = task(db, intent=GOAL)
    service.transition_node(whole, "active", db=db)
    attach(db, whole, "helper")
    submit(db, "helper")
    harvest(db)
    assert service.get_node(whole, db=db).state == "review_requested"
    edit(db, whole, intent=NEW_GOAL)
    assert notices(db, "helper") == []

    result = act(db, service.get_node(whole, db=db).plan_id, "reject", whole, feedback="Count again.")

    assert isinstance(result, dict), result
    (row,) = db.execute(
        "SELECT content FROM messages WHERE thread_id='helper' AND id LIKE 'plan-wake:revision_requested:%'",
    ).fetchall()
    assert json.loads(row["content"].split("\n", 1)[1])["asked"]["intent"] == NEW_GOAL


# A reviewer whose findings are posted in public


@pytest.mark.parametrize("mid_turn", [False, True])
@pytest.mark.parametrize("state", ["pending", "active"])
@pytest.mark.parametrize("edited", ["run", "piece"])
def test_a_public_reviewer_is_sent_nothing_when_the_goal_above_its_step_is_edited(db, edited, state, mid_turn):
    whole, phase, steps = shop(db, PUBLIC)
    if state == "active":
        service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")
    attach(db, steps["Estimate"], "helper")
    if mid_turn:
        running(db, "reviewer")

    edit(db, phase.id if edited == "run" else whole.id, intent="Another goal.")

    assert db.execute(
        "SELECT id FROM messages WHERE thread_id='reviewer' AND id LIKE 'plan-wake:%'",
    ).fetchall() == []


def test_a_public_reviewers_helper_is_sent_nothing(db):
    whole, phase, steps = shop(db, PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")
    attach(db, task(db, owner="reviewer"), "second", sender="reviewer")

    edit(db, whole.id, intent=NEW_GOAL)
    edit(db, phase.id, intent="Another goal.")

    assert notices(db, "second") == []


def test_an_edit_of_a_public_reviewers_own_step_sends_the_text_as_it_was(db):
    _whole, _phase, steps = shop(db, PUBLIC)
    service.transition_node(steps["Review"], "active", db=db)
    attach(db, steps["Review"], "reviewer", version="v1")

    edit(db, steps["Review"], acceptance_criteria="Anyone can follow it")

    (row,) = notices(db, "reviewer")
    facts = json.loads(row["content"].split("\n", 1)[1])
    assert row["content"] == line("Review", 2) + "\n" + json.dumps({
        "intent_revision": {
            "node_id": steps["Review"], "requirements_revision": 2, "title": "Review", "intent": "",
            "acceptance_criteria": "Anyone can follow it",
        },
        "next": facts["next"],
    }, sort_keys=True)
    assert "intent" not in (facts["next"]["selected"] or {})


# A lookup that fails


def test_a_failed_lookup_sends_the_plain_text_and_the_edit_stands(db, monkeypatch, caplog):
    from plans import asked

    _whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    monkeypatch.setattr(asked, "resolve", _boom)

    edit(db, steps["Estimate"], acceptance_criteria="The estimate adds up twice")

    assert service.get_node(steps["Estimate"], db=db).acceptance_criteria == "The estimate adds up twice"
    assert told(db, "helper")[1]["intent_revision"] == {
        "node_id": steps["Estimate"], "requirements_revision": 2, "title": "Estimate", "intent": "",
        "acceptance_criteria": "The estimate adds up twice",
    }
    assert len([record for record in caplog.records if record.name == "plans.asked"]) == 1


def test_a_failed_lookup_sends_nobody_a_new_notice_and_the_edit_stands(db, monkeypatch, caplog):
    from plans import asked

    whole, _phase, steps = shop(db)
    attach(db, steps["Estimate"], "helper")
    monkeypatch.setattr(asked, "resolve", _boom)

    edit(db, whole.id, intent=NEW_GOAL)

    assert service.get_node(whole.id, db=db).intent == NEW_GOAL
    assert notices(db, "helper") == []
    assert len([record for record in caplog.records if record.name == "plans.asked"]) == 1


def _boom(*_args, **_kwargs):
    raise RuntimeError("the lookup failed")


# What it costs


def test_neither_the_walk_nor_the_stale_check_scans_the_plan_table(db):
    from plans import plan_wake_intent

    whole, _phase, _steps = shop(db)
    reads = (
        (plan_wake_intent.under_sql(db), (json.dumps([whole.id]), whole.plan_id)),
        (plan_wake_intent.handed_sql(db), (whole.plan_id,)),
        ("SELECT requirements_revision FROM plan_nodes WHERE id=?", (whole.id,)),
    )
    for sql, values in reads:
        steps = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", values)]
        assert not [step for step in steps if step.startswith("SCAN") and "SCAN u" not in step
                    and "json_each" not in step and "under" not in step], steps
        assert any("SEARCH" in step for step in steps)
    assert any("idx_plan_nodes_open" in row["detail"] for row in db.execute(
        f"EXPLAIN QUERY PLAN {reads[0][0]}", reads[0][1]))


def test_the_walk_reads_a_helper_thread_once_however_many_tasks_it_was_reached_by(db):
    whole = task(db, intent=GOAL)
    attach(db, whole, "helper")
    thread(db, "second", spawned_by="helper")
    for title in ("One", "Two"):
        attach(db, task(db, owner="helper", title=title), f"for-{title}", sender="helper")

    edit(db, whole, intent=NEW_GOAL)

    assert [len(notices(db, name)) for name in ("helper", "for-One", "for-Two", "second")] == [1, 1, 1, 0]
    assert DONE not in told(db, "helper")[0]
