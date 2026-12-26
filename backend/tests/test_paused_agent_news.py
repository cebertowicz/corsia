"""Plan news that arrives while its agent is paused is kept, not dropped (#4487).

Pause contract rule 2: it starts no Turn, and the agent's next digest says it
whole. Each case writes the news through its own producer, once during the pause
and once just before it, when the wake is still queued as the pause lands.
"""

from __future__ import annotations

import json
import uuid

import pytest

import tests.review_settle_helpers as runs
import tests.test_child_parent_notice_conditions as conditions
import tests.test_child_parent_notice_silent_child as silent
import tests.test_child_parent_notice_working_child as rounds
import tests.test_plan_conductor_task_adds as adds
import tests.test_plan_cross_plan_dependency as cross
import tests.test_plan_system_user_steps as person_steps
import tests.test_review_settle_script as settles
from tests.child_parent_notice_helpers import (
    begin_worker_turn, delegated, end_worker_turn, other_open_step, seeded_db, wakes,
)
from tests.test_child_parent_notice_dead_child import _complete
from tests.test_plan_conductor_task_adds import db as conductor_db  # noqa: F401 - fixture
from tests.test_plan_reconcile_release import db as step_db, seed_threads  # noqa: F401 - fixtures

ORDERS = pytest.mark.parametrize("order", ["during_the_pause", "queued_before_it"])


def _change(db, thread: str, operation: str) -> None:
    """Pause or resume the agent, as the person."""
    from plans.boundary import PlanActor, mutate

    plan = db.execute(
        "SELECT * FROM plans WHERE owner_kind='thread' AND owner_id=?", (thread,)).fetchone()
    user = db.execute("SELECT user_id FROM threads WHERE id=?", (thread,)).fetchone()[0]
    mutate(plan["id"], operation, {"expected_revision": plan["revision"]},
           actor=PlanActor(None, user, None, kind="user"), provenance="test.paused_news",
           mutation_id=uuid.uuid4().hex, db=db)
    db.commit()


def _kept(db, thread: str, order: str, news) -> list[str]:
    """What the resumed agent is told arrived, after no Turn started in the pause."""
    from infra.passive_changes import materialize_pending_digest
    from infra.thread_inputs import start_idle_turn

    materialize_pending_digest(db, thread)
    db.execute("DELETE FROM messages WHERE thread_id=? AND delivery_state='queued'", (thread,))
    if order == "queued_before_it":
        news()
        _change(db, thread, "pause")
    else:
        _change(db, thread, "pause")
        news()
    db.commit()
    assert start_idle_turn(thread, turn_id="in-pause", boot_epoch="b", started_at="t", db=db) is None
    db.commit()
    _change(db, thread, "resume")
    materialize_pending_digest(db, thread)
    db.commit()
    rows = db.execute(
        "SELECT content FROM messages WHERE thread_id=? AND id LIKE 'context-digest:%'", (thread,))
    mark = "- Arrived while paused: "
    return [line.removeprefix(mark) for row in rows
            for line in row["content"].splitlines() if line.startswith(mark)]


@ORDERS
@pytest.mark.parametrize(("end", "says"), [
    ("accept", "is done; Merge my PR can go."),
    ("fail", "failed; Merge my PR cannot go until you remove that dependency or close it."),
    ("close_node", "was closed before it was done; Merge my PR no longer waits on it."
                   " Check whether it still needs that work."),
    ("archive_node", "was archived before it was done; Merge my PR no longer waits on it."
                     " Check whether it still needs that work."),
])
def test_the_end_of_a_task_it_waited_on_in_another_plan(end, says, order) -> None:
    db = cross._db()
    infra, fix, _lane, merge = cross._setup(db)

    def act(operation: str, **params) -> None:
        cross._update(db, infra.id, operation, {
            "node_id": fix.id, "expected_revision": cross._revision(db, fix.id), **params,
        }, actor=cross.INFRA)

    def news() -> None:
        if end == "accept":
            cross._submit(db, infra.id, fix.id)
            act(end, verification_result="passed")
        elif end == "fail":
            act("activate")
            act(end, evidence="It broke")
        else:
            act(end, **({"reason": "Not needed"} if end == "close_node" else {}))

    assert _kept(db, "lane", order, news) == [
        f"Fix the dev test in Infrastructure's plan {says} (node {merge.id})"]


@ORDERS
@pytest.mark.parametrize("local_only", [False, True], ids=["open", "local_only"])
def test_the_end_of_a_task_a_conductor_added(
    conductor_db, monkeypatch, local_only, order,  # noqa: F811
) -> None:
    """A Local only chat's words stay out of the line; the task is still named by id."""
    import infra.local_only as rule
    from plans import closure, service

    db = conductor_db
    monkeypatch.setattr(rule, "_is_cloud", lambda selector, *, db: True)
    lane = service.ensure_plan("thread", "lane", db=db)
    service.ensure_plan("thread", "project-conductor", db=db)
    db.commit()
    node = adds._add(db, lane.id, adds.PROJECT_CONDUCTOR)
    if local_only:
        db.execute("UPDATE threads SET local_only=1 WHERE id='lane'")
    db.commit()

    [line] = _kept(db, "project-conductor", order, lambda: closure.close_node(
        node["id"], reason="Forty short on Friday", actor_id="lane", provenance="test", db=db))

    assert line.count(node["id"]) == 1
    assert ("Forty short on Friday" in line) is not local_only
    assert ("Refresh lane context" in line) is not local_only


@ORDERS
@pytest.mark.parametrize("own_task", [False, True], ids=["no_task", "task_waiting"])
@pytest.mark.parametrize("closed", [False, True], ids=["settled", "closed"])
def test_the_end_of_a_step_the_system_opened_for_the_person(
    step_db, closed, own_task, order,  # noqa: F811
) -> None:
    from plans import public

    db = step_db
    plan = person_steps.owner_plan(db)
    if own_task:
        mine = person_steps.task(db, plan.id, "Read the page", intent="Finish")
        person_steps.select(db, plan.id, mine.id)
    step = person_steps._open(db)

    def news() -> None:
        if closed:
            public.close_user_step(
                db, step, reason="Page left", provenance=person_steps.PROVENANCE)
        else:
            person_steps._settle(db, step)

    kept = _kept(db, "owner", order, news)

    why = " Reason: Page left" if closed else ""
    assert len([line for line in kept if line.endswith(
        f"was closed by another actor. (node {step}){why}")]) == 1


@ORDERS
def test_a_changed_goal_on_a_step_it_was_handed(order) -> None:
    db = seeded_db()
    plan, _phase, steps = runs.run(db, runs.THREE)
    runs.hand(db, steps["build"], "builder")
    runs.work(db, "builder")
    db.commit()

    kept = _kept(db, "builder", order, lambda: runs.act(
        db, plan.id, "edit", steps["build"], acceptance_criteria="Built in blue"))

    assert kept == ["Intent on build is now revision 2. Re-check your work against this"
                    f" revision before continuing. (node {steps['build']})"]


def _worker_news(db, plan, node, news: str) -> None:
    """Make one thing happen to the worker, through the writer that reports it."""
    from plans import delegation_child_lifecycle, later_fields, mutations
    from plans.delegation_lost_ask import notify_ask_not_run

    if news == "blocker":
        conditions._wait_on(db, plan, node, reason="Needs the upstream fixture")
    elif news == "drafted_decision":
        conditions._drafted(db, node, plan)
    elif news == "failed_step":
        mutations.fail_node(node.id, actor_id="worker", db=db)
        end_worker_turn(db)
    elif news == "stopped_with_later":
        later_fields.flip(
            db, node.id, later=True, reason="Not now", actor_id="worker", provenance="test",
        )
        end_worker_turn(db)
    elif news == "message_not_run":
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,metadata,active_turn_id,"
            "delivery_state) VALUES ('lost','worker','user','x','t',?,'turn-1','failed')",
            (json.dumps({"from_thread": "parent"}),))
        notify_ask_not_run(db, "worker", turn_id="turn-1", error="start refused")
    elif news == "returned_nothing":
        end_worker_turn(db)
    elif news == "archived":
        delegation_child_lifecycle.on_child_thread_archived(db, "worker", archived_at="t1")
    elif news == "deleted":
        delegation_child_lifecycle.on_child_thread_ended(db, "worker", reason="deleted")
    else:
        error = "The build crashed" if news == "errored" else "You've hit your session limit."
        _complete("worker", outcome="error", error=error, turn_id="turn-1", db=db)


@ORDERS
@pytest.mark.parametrize(("news", "says"), [
    ("blocker", "raised a blocker on itself it cannot clear: Needs the upstream fixture"),
    ("drafted_decision", '"tradeoff": "Rows are simpler; columns are faster."'),
    ("failed_step", "A step of the work delegated for Delegate work failed"),
    ("message_not_run", "did not run: its Turn failed to start: start refused"),
    ("stopped_with_later", "stopped with its work still open"),
    ("returned_nothing", "it returned nothing, so the work is not underway"),
    ("archived", "was archived with work still open"),
    ("deleted", "was deleted with work still open"),
    ("errored", "ended its Turn in error: The build crashed"),
    ("refused", "cannot run on native/model: You've hit your session limit."),
])
def test_what_a_worker_reports(news, says, order) -> None:
    """The line carries the wake's facts too: the ids, and a drafted decision's options."""
    db = seeded_db()
    _step, plan, node = delegated(db, with_worker_node=news != "returned_nothing")
    if news == "failed_step":
        other_open_step(db, plan)
        from plans import service

        service.transition_node(node.id, "active", actor_id="worker", db=db)
    begin_worker_turn(db)
    db.commit()

    [line] = _kept(db, "parent", order, lambda: _worker_news(db, plan, node, news))

    assert says in line
    facts = json.loads(line[line.index('{"'):])
    assert facts["worker_thread_id"] == "worker"
    if news == "drafted_decision":
        from plans import decisions

        assert decisions.read(facts["decision_id"], db=db)["title"] == "Pick the storage shape"
        assert [option["label"] for option in facts["options"]] == ["Rows", "Columns"]


def _stops_with_later(db, *, paused: str, ready_step: bool) -> list[str]:
    """End the worker's Turn inside a pause, one step set aside; return the stops told."""
    _step, plan, node = delegated(db)
    if ready_step:
        other_open_step(db, plan)
    begin_worker_turn(db)
    db.commit()
    _change(db, paused, "pause")
    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()
    return [str(row["id"]) for row in wakes(db) if ":child_stopped_open:" in str(row["id"])]


def test_a_worker_the_resume_restarts_has_not_stopped() -> None:
    """It still has a step it can do: its parent is told nothing and the resume wakes it."""
    from automation import plan_liveness

    db = seeded_db()

    assert _stops_with_later(db, paused="parent", ready_step=True) == []
    _change(db, "parent", "resume")
    assert plan_liveness.wake_for("worker", db)["status"] == plan_liveness.ARMED


def test_a_pause_on_the_worker_alone_wakes_no_running_parent() -> None:
    db = seeded_db()

    assert _stops_with_later(db, paused="worker", ready_step=False) == []


@pytest.mark.parametrize(("helper_alone", "handed_later", "told"), [
    pytest.param(False, False, 0, id="helper_paused_with_it"),
    pytest.param(False, True, 0, id="helper_paused_with_it_on_a_later_step"),
    pytest.param(True, False, 1, id="helper_paused_on_its_own"),
])
def test_a_worker_whose_step_is_with_a_paused_helper(helper_alone, handed_later, told) -> None:
    """It waits on its helper, which the resume lets go on, unless the helper has a pause of its own."""
    from plans import later_fields, mutations, service

    db = seeded_db()
    _step, plan, node = delegated(db)
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at)"
        " VALUES ('helper','user-1','project-1','worker','native/model','t','t')")
    handed = other_open_step(db, plan)
    helper_plan = service.ensure_plan("thread", "helper", db=db)
    service.add_node(helper_plan.id, kind="task", title="Part", acceptance_criteria="Done", db=db)
    mutations.attach_spawned_thread(handed.id, "helper", db=db)
    if handed_later:
        later_fields.flip(db, handed.id, later=True, reason="Not now", actor_id="worker", provenance="test")
    begin_worker_turn(db)
    db.commit()
    if helper_alone:
        _change(db, "helper", "pause")
    _change(db, "parent", "pause")

    _worker_news(db, plan, node, "stopped_with_later")
    db.commit()

    assert len([row for row in wakes(db) if ":child_stopped_open:" in str(row["id"])]) == told


def _queued(db, thread: str) -> list[str]:
    """The plan wakes still waiting to start this agent's Turn."""
    return [str(row["content"]) for row in wakes(db, thread) if row["delivery_state"] == "queued"]


@ORDERS
@pytest.mark.parametrize("news", ["return", "pass", "fail"])
def test_a_workers_return_and_a_reviewers_verdict(news, order) -> None:
    """Taken before the pause it is kept; handed back inside one it is taken after resume."""
    db = seeded_db()
    plan, _phase, steps = runs.run(db, runs.TWO)
    step = steps["build" if news == "return" else "review"]
    if news == "return":
        runs.hand(db, step, "builder")
        runs.submit(db, "builder", evidence="Built it all")
    else:
        runs.build_done(db, plan.id, steps["build"])
        runs.hand(db, step, "reviewer")
        runs.submit(db, "reviewer", verdict=news, evidence="Checked it all")
    db.commit()

    kept = _kept(db, runs.AUTHOR, order, lambda: runs.harvest(db))

    after = {"return": "review_requested", "pass": "accepted", "fail": "closed"}[news]
    if order == "during_the_pause":
        assert kept == []
        assert runs.service._node_row(db, step)["state"] == "active"
        assert runs.harvest(db) == [step]
        kept = _queued(db, runs.AUTHOR)
    [line] = kept
    assert runs.service._node_row(db, step)["state"] == after
    assert ("Built it all" if news == "return" else "Checked it all") in line
    assert ('"next"' in line) is (order == "during_the_pause")


@ORDERS
@pytest.mark.parametrize(("reported", "says"), [
    ({"verdict": "pass"}, "The review of review passed."),
    ({"verdict": "fail"}, "The review of review failed; the findings are on revision"),
    ({"version": "v2"}, "The review of review was sent back, not failed"),
    ({"verdict": None, "cause": "stopped"},
     "review's check script check-totals produced no result (stopped), so the step is still in review"),
])
def test_what_a_settle_script_reports(reported, says, order) -> None:
    db = seeded_db()
    _phase, review = settles.scripted(db)
    settles.pending(db, review)
    db.commit()

    [line] = _kept(db, runs.AUTHOR, order, lambda: settles.report(db, review, **reported))

    assert line.startswith(says)
    assert review in line
    assert '"next"' not in line
    assert ("Totals off for refunds." in line) is (reported.get("verdict") is not None)


@ORDERS
def test_another_round_from_a_worker_that_had_returned(order) -> None:
    from automation import plan_liveness_terminal
    from automation.turn_end_effects import PendingTurnEndEffects

    db = seeded_db()
    step = rounds._returned(db)
    rounds._turn(db, "turn-round", status="completed", started_at=rounds._now_naive())
    db.commit()

    [line] = _kept(db, "parent", order, lambda: plan_liveness_terminal.on_thread_turn_complete(
        "worker", db=db, effects=PendingTurnEndEffects()))

    assert line.startswith("The child delegated for Delegate work")
    assert json.loads(line[line.index('{"'):]) == {
        "node_id": step.id, "worker_thread_id": "worker"}


@ORDERS
def test_a_silent_worker(order) -> None:
    db = seeded_db()
    delegated(db)
    begin_worker_turn(db)
    db.commit()

    [line] = _kept(db, "parent", order, lambda: silent._sweep(db))

    assert "has been silent for" in line
    assert silent._sweep(db) == []
