"""A workflow run's end settles what waits on it (#3145).

The run's phase keeps its stored state when the run ends (its record is the
``workflow_run_ended`` event), so a dependency on the run reads that record:
completed meets it, failed is a prerequisite that will never be met.
"""

import pytest

from infra.database import get_db
from plans import admission, cross_plan, node_waits
from tests.test_workflow_runs import Run, SHIP_BODY

# These tests read the queued wake. Driving it would start a real Turn that can outlive the test's event loop.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("held_wake_drives")]

STEPS = (
    "    - {id: draft, required: true, check: Draft exists, difficulty: {default: routine}}\n"
    "    - {id: review, required: true, after: [draft], check: Review passes, difficulty: {default: routine}}\n"
)


def _args(run, node, **extra):
    return {"node_id": node, "expected_revision": run.revision(node), **extra}


async def _waiting_on_a_run(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, STEPS)})
    started = await run.start("ship")
    phase = started["node"]["id"]
    draft, review = (step["id"] for step in started["steps"])
    added = await run.update("add", {
        "title": "Publish the notes", "acceptance_criteria": "Published", "size": "XS", "intent": "Publish",
    })
    task = added["node"]["id"]
    edge = await run.update("add_dependency", _args(run, task, depends_on_node_id=phase))
    assert not isinstance(edge, str), edge
    return run, phase, draft, review, task


def _causes(task):
    db = get_db()
    try:
        return admission.project(task, db=db)["causes"], node_waits.unmet_prerequisites(db, [task])
    finally:
        db.close()


def _settled(monkeypatch):
    told = []
    original = cross_plan.prerequisite_settled
    monkeypatch.setattr(
        cross_plan, "prerequisite_settled",
        lambda connection, node_id, **kw: (told.append(node_id), original(connection, node_id, **kw)),
    )
    return told


async def test_a_completed_run_meets_the_dependency_on_it(isolated_db, tmp_path, monkeypatch):
    run, phase, draft, review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    told = _settled(monkeypatch)
    causes, _ = _causes(task)
    assert [cause["reason_key"] for cause in causes] == ["dependency"]

    for step in (draft, review):
        done = await run.update("mark_done", _args(run, step, evidence="done", verification_result="passed"))
        assert not isinstance(done, str), done

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "pending"}]
    causes, unmet = _causes(task)
    assert causes == [] and unmet == {}
    assert phase in told
    assert [row["event"] for row in run.rows(
        "SELECT event FROM plan_node_events WHERE node_id=? AND event LIKE 'blocked_%' ORDER BY rowid", task,
    )] == ["blocked_raised", "blocked_cleared"]


async def test_a_failed_run_is_a_failed_prerequisite(isolated_db, tmp_path, monkeypatch):
    run, phase, draft, _review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    told = _settled(monkeypatch)

    failed = await run.update("fail", _args(run, draft))
    assert not isinstance(failed, str), failed

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "pending"}]
    causes, _ = _causes(task)
    assert [cause["reason_key"] for cause in causes] == ["dependency_failed"]
    assert phase in told


async def test_a_run_still_open_keeps_its_dependent_waiting(isolated_db, tmp_path, monkeypatch):
    run, _phase, draft, _review, task = await _waiting_on_a_run(tmp_path, monkeypatch)

    await run.update("mark_done", _args(run, draft, evidence="done", verification_result="passed"))

    causes, _ = _causes(task)
    assert [cause["reason_key"] for cause in causes] == ["dependency"]


async def _finish_task(run, task):
    started = await run.update("start", _args(run, task))
    if isinstance(started, str):
        return started
    return await run.update("mark_done", _args(run, task, evidence="published", verification_result="passed"))


async def test_a_completed_run_lets_its_dependent_be_accepted(isolated_db, tmp_path, monkeypatch):
    """Acceptance reads the edge as admission does (#4208), and the edge stays."""
    run, phase, draft, review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    for step in (draft, review):
        await run.update("mark_done", _args(run, step, evidence="done", verification_result="passed"))

    done = await _finish_task(run, task)

    assert not isinstance(done, str), done
    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", task) == [{"state": "accepted"}]
    assert run.rows(
        "SELECT depends_on_node_id FROM plan_node_dependencies WHERE node_id=?", task,
    ) == [{"depends_on_node_id": phase}]


async def test_acceptance_refuses_while_the_run_is_open_or_failed(isolated_db, tmp_path, monkeypatch):
    from plans import review_verification

    run, _phase, draft, _review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    node = run.rows("SELECT * FROM plan_nodes WHERE id=?", task)[0]
    db = get_db()
    try:
        with pytest.raises(Exception, match="all required work to be settled"):
            review_verification._require_dependencies_settled(db, node)
    finally:
        db.close()

    await run.update("fail", _args(run, draft))
    db = get_db()
    try:
        with pytest.raises(Exception, match="all required work to be settled"):
            review_verification._require_dependencies_settled(db, node)
    finally:
        db.close()


OPTIONAL_STEPS = (
    "    - {id: draft, required: true, check: Draft exists, difficulty: {default: routine}}\n"
    "    - {id: polish, required: false, after: [draft], check: Polished, difficulty: {default: routine}}\n"
)


async def _waited_on_from_another_plan(tmp_path, monkeypatch, steps):
    """A run in one thread's plan, and a task in another thread's plan that waits on it."""
    from plans import dependencies, service
    from tests.event_routing_helpers import mk_thread

    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, steps)})
    started = await run.start("ship")
    phase = started["node"]["id"]
    other = mk_thread("run-end-dependent-owner")
    db = get_db()
    try:
        plan = service.ensure_plan("thread", other, db=db)
        task = service.add_node(
            plan.id, kind="task", title="Publish the notes", acceptance_criteria="Published",
            provenance="test.run_end", db=db,
        ).id
        db.commit()
        dependencies.add_dependency(task, phase, provenance="test.run_end", db=db)
        db.commit()
    finally:
        db.close()
    return run, phase, [step["id"] for step in started["steps"]], other, task


def _wakes(run, thread_id):
    return [row["id"] for row in run.rows(
        "SELECT id FROM messages WHERE thread_id=? AND id LIKE 'plan-wake:prerequisite_settled:%'"
        " ORDER BY input_order",
        thread_id,
    )]


def _blocked_events(run, task):
    return [row["event"] for row in run.rows(
        "SELECT event FROM plan_node_events WHERE node_id=? AND event LIKE 'blocked_%' ORDER BY rowid", task,
    )]


async def _done(run, node):
    done = await run.update("mark_done", _args(run, node, evidence="done", verification_result="passed"))
    assert not isinstance(done, str), done
    return done


async def test_a_run_in_another_plan_tells_its_dependent_once_when_it_completes(isolated_db, tmp_path, monkeypatch):
    run, phase, (draft, review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)

    await _done(run, draft)
    assert _wakes(run, other) == []
    await _done(run, review)

    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:done")
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task) == ["blocked_raised", "blocked_cleared"]


async def test_accepting_a_runs_last_step_with_a_follow_up_does_not_end_it(isolated_db, tmp_path, monkeypatch):
    """The follow-up is the rest of the step: nothing is told until it settles (review of #3182)."""
    run, phase, (draft, review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    await _done(run, draft)
    activated = await run.update("activate", _args(run, review))
    assert not isinstance(activated, str), activated
    submitted = await run.update("request_review", _args(run, review, evidence="Reviewed"))
    assert not isinstance(submitted, str), submitted

    followed = await run.update("accept_with_follow_up", _args(
        run, review, verification_result="passed", title="Fix the typo",
        acceptance_criteria="Typo fixed", size="XS",
    ))
    assert not isinstance(followed, str), followed

    assert _wakes(run, other) == []
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency"]
    assert _blocked_events(run, task) == ["blocked_raised"]

    follow_up = run.rows(
        "SELECT id FROM plan_nodes WHERE follow_up_of=? ORDER BY created_at", review,
    )[0]["id"]
    await _done(run, follow_up)

    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:done")
    assert _causes(task) == ([], {})


async def test_archiving_a_runs_last_open_optional_step_ends_it_and_tells_its_dependent(
    isolated_db, tmp_path, monkeypatch,
):
    run, phase, (draft, polish), other, task = await _waited_on_from_another_plan(
        tmp_path, monkeypatch, OPTIONAL_STEPS,
    )
    await _done(run, draft)
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency"]

    archived = await run.update("archive_node", _args(run, polish))
    assert not isinstance(archived, str), archived

    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:done")
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task) == ["blocked_raised", "blocked_cleared"]


async def test_archiving_a_finished_runs_steps_keeps_its_dependent_free(isolated_db, tmp_path, monkeypatch):
    """A run's end is recorded once; cleaning up its steps afterwards does not undo it (review of #3182)."""
    run, _phase, (draft, review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    for step in (draft, review):
        await _done(run, step)
    assert _causes(task) == ([], {})

    for step in (review, draft):
        archived = await run.update("archive_node", _args(run, step))
        assert not isinstance(archived, str), archived

    assert _causes(task) == ([], {})
    assert _blocked_events(run, task) == ["blocked_raised", "blocked_cleared"]
    assert len(_wakes(run, other)) == 1


async def test_a_completed_run_stops_its_dependents_waiting_time(isolated_db, tmp_path, monkeypatch):
    """Waiting time reads the run's end the way waits do: a freed dependent stops counting it."""
    from datetime import datetime, timedelta, timezone

    from plans import node_cost, node_waiting

    run, phase, draft, review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    for step in (draft, review):
        done = await run.update("mark_done", _args(run, step, evidence="done", verification_result="passed"))
        assert not isinstance(done, str), done
    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "pending"}]

    later = datetime.now(timezone.utc) + timedelta(hours=1)
    db = get_db()
    try:
        waited = node_waiting.own_waiting(db, [task], later, node_cost._rows_in)
    finally:
        db.close()
    assert waited.get(task, 0) < 60, waited


async def _start(run, phase):
    started = await run.update("start", _args(run, phase))
    assert not isinstance(started, str), started


async def test_a_started_run_that_completes_meets_the_dependency_on_it(isolated_db, tmp_path, monkeypatch):
    """Starting the run's phase leaves it active for good; its recorded end still settles it (#5163)."""
    run, phase, (draft, review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    await _start(run, phase)

    await _done(run, draft)
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency"]
    assert _wakes(run, other) == []
    await _done(run, review)

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "active"}]
    assert _causes(task) == ([], {})
    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:done")
    assert _blocked_events(run, task) == ["blocked_raised", "blocked_cleared"]


async def test_a_started_run_that_fails_is_a_failed_prerequisite(isolated_db, tmp_path, monkeypatch):
    run, phase, (draft, _review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    await _start(run, phase)

    failed = await run.update("fail", _args(run, draft))
    assert not isinstance(failed, str), failed

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "active"}]
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency_failed"]
    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:failed")


async def test_handing_a_finished_run_in_for_review_keeps_its_dependent_free(isolated_db, tmp_path, monkeypatch):
    """A waiter freed by the run's end stays free whatever open state the phase moves to next."""
    run, phase, draft, review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    await _start(run, phase)
    for step in (draft, review):
        await _done(run, step)
    assert _causes(task) == ([], {})

    submitted = await run.update("request_review", _args(run, phase, evidence="All steps done"))
    assert not isinstance(submitted, str), submitted

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase) == [{"state": "review_requested"}]
    assert _causes(task) == ([], {})


async def test_a_started_runs_waiting_time_ends_when_the_run_does(isolated_db, tmp_path, monkeypatch):
    from plans import node_waiting

    pending = [("pending", 0.0, 10.0), ("active", 10.0, 50.0)]
    ended = {"_recorded_at": "1970-01-01T00:00:30+00:00", "outcome": "completed"}
    assert node_waiting._read_by_waiters(pending, ended) == [
        ("pending", 0.0, 10.0), ("active", 10.0, 30.0), ("accepted", 30.0, 50.0),
    ]
    # Settled by hand after it ended: that stretch reads as stored.
    settled = [("active", 0.0, 40.0), ("closed", 40.0, 50.0)]
    assert node_waiting._read_by_waiters(settled, ended) == [
        ("active", 0.0, 30.0), ("accepted", 30.0, 40.0), ("closed", 40.0, 50.0),
    ]


@pytest.mark.parametrize("start", [False, True])
async def test_marking_a_finished_run_done_by_hand_does_not_tell_its_dependent_again(
    isolated_db, tmp_path, monkeypatch, start,
):
    run, phase, steps, other, _task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    if start:
        await _start(run, phase)
    for step in steps:
        await _done(run, step)
    told = _wakes(run, other)
    assert len(told) == 1

    await _done(run, phase)

    assert _wakes(run, other) == told


async def test_failing_a_finished_run_by_hand_still_tells_its_dependent(isolated_db, tmp_path, monkeypatch):
    """What the dependent reads changed from done to failed, so that is news."""
    run, phase, steps, other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    for step in steps:
        await _done(run, step)

    failed = await run.update("fail", _args(run, phase))
    assert not isinstance(failed, str), failed

    assert [wake.rsplit(":", 1)[-1] for wake in _wakes(run, other)] == ["done", "failed"]
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency_failed"]


@pytest.mark.parametrize("start", [False, True])
async def test_moving_a_runs_last_open_work_out_ends_it_and_tells_its_dependent_once(
    isolated_db, tmp_path, monkeypatch, start,
):
    """A move ends the run as a settle does, and says so then; marking the run done later is no news."""
    run, phase, steps, other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    if start:
        await _start(run, phase)
    extra = await run.update("add", {
        "title": "Tidy the notes", "acceptance_criteria": "Tidy", "size": "XS", "intent": "Tidy", "parent_id": phase,
    })
    assert not isinstance(extra, str), extra
    home = await run.update("add", {"title": "Later work", "acceptance_criteria": "Done", "kind": "phase", "intent": "Tidy"})
    assert not isinstance(home, str), home
    for step in steps:
        await _done(run, step)
    assert _wakes(run, other) == []

    moved = await run.update("edit", _args(run, extra["node"]["id"], parent_id=home["node"]["id"]))
    assert not isinstance(moved, str), moved

    told = _wakes(run, other)
    assert len(told) == 1 and told[0].endswith(f":{phase}:done")
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task) == ["blocked_raised", "blocked_cleared"]

    await _done(run, phase)
    assert _wakes(run, other) == told


async def test_marking_a_run_done_tells_a_dependent_its_end_never_told(isolated_db, tmp_path, monkeypatch):
    """A started run that ended on an older build told nobody; settling it by hand still does."""
    run, phase, steps, other, _task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    await _start(run, phase)
    with monkeypatch.context() as older:
        older.setattr(cross_plan, "prerequisite_settled", lambda *_args, **_kw: None)
        for step in steps:
            await _done(run, step)
    assert _wakes(run, other) == []

    await _done(run, phase)

    wakes = _wakes(run, other)
    assert len(wakes) == 1 and wakes[0].endswith(f":{phase}:done")


@pytest.mark.parametrize("start", [False, True])
async def test_accepting_a_finished_run_with_a_follow_up_does_not_tell_its_dependent_again(
    isolated_db, tmp_path, monkeypatch, start,
):
    run, phase, steps, other, _task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    if start:
        await _start(run, phase)
    for step in steps:
        await _done(run, step)
    told = _wakes(run, other)
    assert len(told) == 1
    if not start:
        await _start(run, phase)
    submitted = await run.update("request_review", _args(run, phase, evidence="All steps done"))
    assert not isinstance(submitted, str), submitted

    followed = await run.update("accept_with_follow_up", _args(
        run, phase, verification_result="passed", title="Fix the typo", acceptance_criteria="Typo fixed", size="XS",
    ))
    assert not isinstance(followed, str), followed

    assert _wakes(run, other) == told


@pytest.mark.parametrize("start", [False, True])
@pytest.mark.parametrize("finished", [0, 1])
async def test_closing_a_run_tells_its_dependent_only_that_it_closed(
    isolated_db, tmp_path, monkeypatch, start, finished,
):
    """Its steps close first and record an end on the way; the close is the one piece of news."""
    run, phase, steps, other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, OPTIONAL_STEPS)
    if start:
        await _start(run, phase)
    for step in steps[:finished]:
        await _done(run, step)

    closed = await run.update("close_node", _args(run, phase, reason="Not wanted any more"))
    assert not isinstance(closed, str), closed

    assert [wake.rsplit(":", 1)[-1] for wake in _wakes(run, other)] == ["closed"]
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task)[-1] == "blocked_cleared"


def _outcomes(run, other):
    return [wake.rsplit(":", 1)[-1] for wake in _wakes(run, other)]


async def _waiting_run_with_finished(tmp_path, monkeypatch, start, finished):
    run, phase, steps, other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, OPTIONAL_STEPS)
    if start:
        await _start(run, phase)
    for step in steps[:finished]:
        await _done(run, step)
    assert _wakes(run, other) == []
    return run, phase, other, task


def _as_person(run, operation, node, **extra):
    from plans.boundary import PlanActor
    from tests.plan_close_next_helpers import plan_update

    user = run.rows("SELECT user_id FROM threads WHERE id=?", run.thread_id)[0]["user_id"]
    db = get_db()
    try:
        plan_update(db, run.plan_id, operation, _args(run, node, **extra), actor=PlanActor(None, user, None, kind="user"))
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("start", [False, True])
@pytest.mark.parametrize("finished", [0, 1])
async def test_a_person_closing_a_run_tells_its_dependent_only_that_it_closed(
    isolated_db, tmp_path, monkeypatch, start, finished,
):
    run, phase, other, task = await _waiting_run_with_finished(tmp_path, monkeypatch, start, finished)

    _as_person(run, "close_node", phase, reason="Not wanted any more")

    assert _outcomes(run, other) == ["closed"]
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task)[-1] == "blocked_cleared"


@pytest.mark.parametrize("start", [False, True])
async def test_a_person_marking_a_run_done_tells_its_dependent_once(isolated_db, tmp_path, monkeypatch, start):
    run, phase, other, task = await _waiting_run_with_finished(tmp_path, monkeypatch, start, 0)

    _as_person(run, "mark_done", phase)

    assert _outcomes(run, other) == ["done"]
    assert _causes(task) == ([], {})


def _end_workers_open_work(run, how):
    """What a worker's plan goes through when its assignment is closed, is failed, or its thread is gone."""
    from plans import delegation_child_lifecycle, plan_write, worker_retirement

    db = get_db()
    try:
        with plan_write.transaction(db):
            if how == "closed":
                worker_retirement.close_open_steps(db, run.plan_id, None, reason="Not wanted")
            elif how == "failed":
                worker_retirement._suppress_open_steps(db, run.plan_id, None)
            else:
                delegation_child_lifecycle.end_open_work(db, run.thread_id, reason="Gone", provenance="test.run_end")
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize(("how", "start", "finished", "told"), [
    ("closed", False, 0, "closed"),
    ("closed", True, 0, "closed"),
    ("closed", True, 1, "closed"),
    ("gone", False, 0, "closed"),
    ("gone", True, 0, "closed"),
    ("gone", True, 1, "closed"),
    ("failed", False, 0, "failed"),
    ("failed", True, 0, "failed"),
    ("failed", True, 1, "failed"),
    # Its finished step keeps a run nobody started in the plan, so nothing settles the run itself: its end is the news.
    ("closed", False, 1, "done"),
    ("gone", False, 1, "done"),
])
async def test_ending_a_workers_open_work_tells_its_runs_dependent_one_outcome(
    isolated_db, tmp_path, monkeypatch, how, start, finished, told,
):
    run, _phase, other, _task = await _waiting_run_with_finished(tmp_path, monkeypatch, start, finished)

    _end_workers_open_work(run, how)

    assert _outcomes(run, other) == [told]


async def _nested_and_outer_waited_on(tmp_path, monkeypatch):
    """An outer run whose last open step is an optional nested run; another plan waits on each of the two."""
    from plans import dependencies, service
    from tests.event_routing_helpers import mk_thread
    from tests.test_workflow_optional_nested_skip import _run

    run = _run(tmp_path, monkeypatch)
    started = await run.start("outer")
    outer, (build, nested) = started["node"]["id"], (step["id"] for step in started["steps"])
    other = mk_thread("nested-run-dependent-owner")
    db = get_db()
    try:
        plan = service.ensure_plan("thread", other, db=db)
        for title, waits_on in (("After the review", nested), ("After it all", outer)):
            task = service.add_node(
                plan.id, kind="task", title=title, acceptance_criteria="Done", provenance="test.run_end", db=db,
            ).id
            db.commit()
            dependencies.add_dependency(task, waits_on, provenance="test.run_end", db=db)
            db.commit()
    finally:
        db.close()
    await _done(run, build)
    assert _wakes(run, other) == []
    return run, outer, nested, other


def _told(run, other):
    return sorted(tuple(wake.rsplit(":", 2)[-2:]) for wake in _wakes(run, other))


async def test_closing_a_nested_run_still_tells_that_the_outer_run_ended(isolated_db, tmp_path, monkeypatch):
    run, outer, nested, other = await _nested_and_outer_waited_on(tmp_path, monkeypatch)

    closed = await run.update("close_node", _args(run, nested, reason="Not needed this time"))
    assert not isinstance(closed, str), closed

    assert _told(run, other) == sorted([(nested, "closed"), (outer, "done")])


async def test_closing_an_outer_run_tells_only_the_closes(isolated_db, tmp_path, monkeypatch):
    run, outer, nested, other = await _nested_and_outer_waited_on(tmp_path, monkeypatch)

    closed = await run.update("close_node", _args(run, outer, reason="Not wanted any more"))
    assert not isinstance(closed, str), closed

    assert _told(run, other) == sorted([(nested, "closed"), (outer, "closed")])


async def _completed_and_told(tmp_path, monkeypatch, start):
    run, phase, steps, other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    if start:
        await _start(run, phase)
    for step in steps:
        await _done(run, step)
    assert _outcomes(run, other) == ["done"]
    return run, phase, other, task


@pytest.mark.parametrize(("by", "start"), [
    ("agent", False), ("agent", True), ("person", False), ("person", True), ("closed", True), ("gone", True),
])
async def test_closing_a_completed_run_is_no_news_to_its_dependent(isolated_db, tmp_path, monkeypatch, by, start):
    """It was done, and told so; "closed before it was done" would be untrue."""
    run, phase, other, task = await _completed_and_told(tmp_path, monkeypatch, start)

    if by == "agent":
        closed = await run.update("close_node", _args(run, phase, reason="Tidying up"))
        assert not isinstance(closed, str), closed
    elif by == "person":
        _as_person(run, "close_node", phase, reason="Tidying up")
    else:
        _end_workers_open_work(run, by)

    assert run.rows("SELECT state FROM plan_nodes WHERE id=?", phase)[0]["state"] == "closed"
    assert _outcomes(run, other) == ["done"]
    assert _causes(task) == ([], {})


@pytest.mark.parametrize("start", [False, True])
async def test_closing_a_completed_run_whose_end_was_never_told_says_it_is_done(
    isolated_db, tmp_path, monkeypatch, start,
):
    """A run that ended before its end was announced: the close is the first the dependent hears."""
    run, phase, steps, other, _task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    if start:
        await _start(run, phase)
    with monkeypatch.context() as before:
        before.setattr(cross_plan, "prerequisite_settled", lambda *args, **kwargs: None)
        for step in steps:
            await _done(run, step)
    assert _wakes(run, other) == []

    closed = await run.update("close_node", _args(run, phase, reason="Tidying up"))
    assert not isinstance(closed, str), closed

    assert _outcomes(run, other) == ["done"]


async def test_a_person_closing_a_completed_run_does_not_tell_its_own_plan_it_was_not_done(
    isolated_db, tmp_path, monkeypatch,
):
    run, phase, draft, review, task = await _waiting_on_a_run(tmp_path, monkeypatch)
    await _done(run, draft)
    await _done(run, review)

    _as_person(run, "close_node", phase, reason="Tidying up")

    assert [wake for wake in _wakes(run, run.thread_id) if wake.endswith(":closed")] == []
    assert _causes(task) == ([], {})


async def accept_workers_returned_step(run, monkeypatch, step):
    """The run's owner returns ``step`` as a worker, and the parent that handed the work out accepts it."""
    import uuid

    from plans import delegation_harvest, mutations, review_verification, service
    from plans.boundary import PlanActor, mutate
    from tests.event_routing_helpers import mk_thread
    from tests.plan_execution_helpers import finish_turn
    from tests.plan_review_helpers import submit_review_evidence

    await _start(run, step)
    returned = await run.update("request_review", _args(run, step, evidence="Reviewed"))
    assert not isinstance(returned, str), returned
    parent = mk_thread("run-end-worker-parent")
    # An idle worker is what lets the acceptance end the rest of its work.
    monkeypatch.setattr(review_verification, "_worker_is_working", lambda *args: False)
    db = get_db()
    try:
        finish_turn(db, run.identity.turn_id)
        plan = service.ensure_plan("thread", parent, db=db)
        delegated = service.add_node(
            plan.id, kind="task", title="Ship the notes", acceptance_criteria="Shipped", spawn_kind="claude-code",
            provenance="test.run_end", db=db,
        ).id
        service.transition_node(delegated, "active", db=db)
        db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (parent, run.thread_id))
        db.execute("UPDATE plans SET parent_plan_id=? WHERE id=?", (plan.id, run.plan_id))
        mutations.attach_spawned_thread(delegated, run.thread_id, db=db)
        submit_review_evidence(delegated, db=db, actor_id=parent)
        assert delegation_harvest.record_round_return(
            db, node=service._node_row(db, delegated), child_plan_id=run.plan_id, parent_plan_id=plan.id,
            worker_thread_id=run.thread_id, turn_id=run.identity.turn_id,
        )
        db.commit()
        user = db.execute("SELECT user_id FROM threads WHERE id=?", (parent,)).fetchone()["user_id"]
        mutate(
            plan.id, "accept",
            {"node_id": delegated, "verification_result": "passed",
             "expected_revision": service._node_row(db, delegated)["revision"]},
            actor=PlanActor(parent, user, None), provenance="test.run_end", mutation_id=uuid.uuid4().hex, db=db,
        )
        db.commit()
    finally:
        db.close()


async def test_accepting_a_worker_whose_last_step_ends_its_started_run_tells_one_outcome(
    isolated_db, tmp_path, monkeypatch,
):
    """The acceptance takes the returned step, which ends the run, and then closes the run's own row."""
    run, phase, (draft, review), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, STEPS)
    await _start(run, phase)
    await _done(run, draft)

    await accept_workers_returned_step(run, monkeypatch, review)

    states = {row["id"]: row["state"] for row in run.rows("SELECT id,state FROM plan_nodes WHERE plan_id=?", run.plan_id)}
    assert (states[review], states[phase]) == ("accepted", "closed")
    assert _outcomes(run, other) == ["done"]
    assert _causes(task) == ([], {})
