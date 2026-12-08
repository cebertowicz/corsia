"""The script a harvest queued settles the review it was queued for.

Nothing here stands in for the platform: the workflow run, the hand-over, the
reviewer's return, the harvest, the queue, the runner's claim and its settle are
the real ones. Only the sandbox is answered with a canned result - a trivial
script standing in for a real one - because what the settle turns on is the
reading the runner took, not how the script was executed.
"""

import json
from datetime import datetime, timezone

import pytest

from automation import public, script_runner, step_script_runs
from automation import script_schedules as store
from automation.script_sandbox import ScriptRun
from infra.conductor import set_corsia_agent
from plans import review_settle_script as script, service
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import (
    ACCEPT, FINDINGS, TWO, act, build_done, ended, hand, harvest, revision_of, run, submit, thread,
    wakes,
)

__all__ = ["db"]

COORDINATOR = "coordinator"
WORKSPACE_COORDINATOR = "workspace-coordinator"
SETTLE = "check-totals"
NOW = datetime.now(timezone.utc).isoformat(timespec="seconds")
#: What the harvest hands the script: the reviewer's verdict and findings, and the version.
STDIN = {"verdict": "pass", "findings": FINDINGS, "version": "v1"}


def line(result="pass", findings=FINDINGS, version="v1"):
    """One script report in the form the runner reads: a verdict object on stdout."""
    return json.dumps({"verdict": {"result": result, "findings": findings, "version": version}})


def _only_the_sandbox_is_faked(monkeypatch):
    """Keep the queue, the claim and the runner real; only the sandbox and the sweep answer canned."""
    monkeypatch.setattr(public, "_wake_sweep", lambda items: None)
    monkeypatch.setattr(script_runner.REGISTRY, "ensure_loaded", lambda conn: None)

    async def inline(owned, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", inline)
    script_runner._in_flight.clear()
    script_runner._holds.clear()


@pytest.fixture
def queued(db, tmp_path, monkeypatch):
    """A script-settled review whose returned verdict the harvest queued for its script.

    The pending settle, the queued run and its binding are the harvest's write,
    not a test's: the reviewer handed back a pass on version v1 and the sweep
    took the return. The script is registered by the scope's coordinator, in the
    author's project, under the name the workflow step named.
    """
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: COORDINATOR)
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: COORDINATOR)
    _only_the_sandbox_is_faked(monkeypatch)
    thread(db, COORDINATOR, spawned_by=None)
    path = tmp_path / "check_totals.py"
    path.write_text("print('the totals are right')")
    schedule = store.create_script(
        COORDINATOR, "project-1", script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name=SETTLE,
    )
    plan, phase, steps = run(db, [TWO[0], {**TWO[1], "settle": SETTLE}])
    build_done(db, plan.id, steps["build"])
    step = steps["review"]
    hand(db, step, "reviewer", version="v1")
    submitted, _leaf = submit(db, "reviewer", verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert step in harvest(db)

    row = db.execute("SELECT run_id, state, stdin FROM step_script_runs").fetchone()
    assert (row["state"], json.loads(row["stdin"])) == ("queued", STDIN)
    return {
        "db": db, "phase": phase, "step": step,
        "run_id": row["run_id"], "schedule": schedule, "path": path,
    }


@pytest.fixture
def workspace_queued(db, tmp_path, monkeypatch):
    """The same queue for a workspace thread, with no coordinator faked.

    ``queued`` replaces ``get_scope_coordinator``, which is what hid the workspace scope:
    here the coordinator is the CORSIA agent ``infra.conductor`` really resolves, the author
    has no project, and the script is registered under the token automation stores for that
    scope. Nothing but the sandbox is answered for.
    """
    _only_the_sandbox_is_faked(monkeypatch)
    thread(db, WORKSPACE_COORDINATOR, project=None, spawned_by=None)
    set_corsia_agent(WORKSPACE_COORDINATOR, db=db)
    db.execute("UPDATE threads SET project_id=NULL WHERE id='parent'")
    # A workspace author hands its steps to workspace threads it owns; the plan refuses a
    # cross-project attach and adopts a worker only from its own spawner.
    thread(db, "builder", project=None)
    thread(db, "reviewer", project=None)
    path = tmp_path / "check_totals.py"
    path.write_text("print('the totals are right')")
    schedule = store.create_script(
        WORKSPACE_COORDINATOR, public.WORKSPACE_SCOPE, script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name=SETTLE,
    )
    plan, phase, steps = run(db, [TWO[0], {**TWO[1], "settle": SETTLE}])
    build_done(db, plan.id, steps["build"], project=None)
    step = steps["review"]
    hand(db, step, "reviewer", version="v1")
    submitted, _leaf = submit(db, "reviewer", verdict="pass", project=None)
    assert isinstance(submitted, dict), submitted
    assert step in harvest(db)

    row = db.execute("SELECT run_id, state, stdin FROM step_script_runs").fetchone()
    assert (row["state"], json.loads(row["stdin"])) == ("queued", STDIN)
    return {
        "db": db, "phase": phase, "step": step,
        "run_id": row["run_id"], "schedule": schedule, "path": path,
    }


async def drive(case, monkeypatch, *, stdout="", code=0, timed_out=False):
    """Run the queued script through the real claim and runner; the sandbox alone answers canned."""
    seen = {}

    async def sandbox(thread_id, project, path, **kwargs):
        seen.update(kwargs, thread_id=thread_id, project=project, path=path)
        return ScriptRun(code, stdout.encode(), b"", timed_out)

    monkeypatch.setattr(script_runner, "run_script", sandbox)
    claims = step_script_runs.claim(NOW, 1, set(), case["db"])
    assert [row.run_id for _, row in claims] == [case["run_id"]]
    await script_runner.run_claimed(claims[0][0], NOW, db=case["db"], step_run=claims[0][1])
    return seen


def run_state(case):
    row = case["db"].execute("SELECT state, cause FROM step_script_runs").fetchone()
    return (row["state"], row["cause"])


async def test_the_scripts_pass_accepts_the_step_and_ends_the_run(queued, monkeypatch):
    handed = await drive(queued, monkeypatch, stdout=line())

    assert handed["stdin"] == json.dumps(STDIN).encode()
    assert handed["run_id"] == queued["run_id"] and handed["path"] == queued["path"]
    assert service._node_row(queued["db"], queued["step"])["state"] == "accepted"
    assert run_state(queued) == ("ended", None)
    assert ended(queued["db"], queued["phase"])[0]["outcome"] == "completed"
    assert wakes(queued["db"], "review_passed")
    assert not wakes(queued["db"], "review_failed")


async def test_the_scripts_fail_sends_the_step_back_with_its_findings(queued, monkeypatch):
    await drive(queued, monkeypatch, stdout=line("fail", "Totals off for refunds."))

    step = service._node_row(queued["db"], queued["step"])
    assert step["state"] == "closed"
    (revision,) = revision_of(queued["db"], queued["step"])
    assert revision["workflow_step"] == "review"
    assert run_state(queued) == ("ended", None)
    # The author's wake carries the script's findings, not just the fact of the fail.
    assert "Totals off for refunds." in " ".join(wakes(queued["db"], "review_failed"))
    assert not wakes(queued["db"], "review_passed")


async def test_work_that_moved_since_the_review_settles_stale(queued, monkeypatch):
    await drive(queued, monkeypatch, stdout=line(version="v2"))

    assert service._node_row(queued["db"], queued["step"])["state"] == "closed"
    assert len(revision_of(queued["db"], queued["step"])) == 1
    assert run_state(queued) == ("ended", None)
    (settled,) = queued["db"].execute(
        "SELECT payload_json FROM plan_node_events WHERE event=?", (script.SETTLED,),
    ).fetchall()
    assert json.loads(settled["payload_json"])["outcome"] == "stale"


@pytest.mark.parametrize("stdout,cause", [
    ("", "no_verdict"),                              # said nothing
    ("the totals are right\n", "crashed"),           # output the runner cannot read is a failed run
    (line() + "\n" + line(), "no_verdict"),          # two of them: which one is the verdict?
    ('{"verdict": {"result": "pass"}}', "no_verdict"),                # no version to check
    ('{"verdict": {"result": "maybe", "version": "v1"}}', "no_verdict"),   # not a verdict word
    ('{"verdict": {"result": "pass", "findings": "   ", "version": "v1"}}', "findings_empty"),  # says nothing
])
async def test_no_readable_verdict_leaves_the_step_in_review(queued, monkeypatch, stdout, cause):
    await drive(queued, monkeypatch, stdout=stdout)

    assert service._node_row(queued["db"], queued["step"])["state"] == "review_requested"
    assert run_state(queued)[0] == "ended"
    (event,) = queued["db"].execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=?",
        (queued["step"], script.NO_RESULT),
    ).fetchall()
    assert json.loads(event["payload_json"])["cause"] == cause
    assert script._pending(queued["db"], queued["step"], "a1") is None
    assert not wakes(queued["db"], "review_passed")


async def test_a_second_report_of_the_same_run_changes_nothing(queued, monkeypatch):
    from infra.database import write_transaction

    await drive(queued, monkeypatch, stdout=line())
    events = queued["db"].execute("SELECT COUNT(*) FROM plan_node_events").fetchone()[0]

    with write_transaction(queued["db"], scope="test_rereport") as connection:
        again = step_script_runs.end(
            connection, queued["run_id"], NOW, verdict={"result": "fail", "findings": "later", "version": "v1"},
        )

    assert again is False
    assert queued["db"].execute("SELECT COUNT(*) FROM plan_node_events").fetchone()[0] == events
    assert service._node_row(queued["db"], queued["step"])["state"] == "accepted"


# --- a run that brought no verdict tells someone -----------------------------

#: A package-wide cause in the shape the runner gives one. The real cause for a script
#: changed on disk is driven below; the two steps on one cause are reported here, because
#: once a mismatch pauses its schedule a later run is refused under a different cause.
CAUSE = "script_changed:schedule-9"


def queued_runs(db):
    """Every settle run queued so far, by the step it belongs to: its run id and attempt."""
    return {
        str(row["node_id"]): (str(row["run_id"]), str(row["attempt_id"]))
        for row in db.execute("SELECT node_id, run_id, attempt_id FROM step_script_runs").fetchall()
    }


def report(case, node, *, cause=None, package_wide=False, verdict=None, version="v1", findings=FINDINGS):
    """Report one queued run through the runner's own settle writer, `step_script_runs.end`.

    Only the sandbox is left out: which reading the run produced is what the test chooses,
    so a package-wide cause can be reported without breaking a script on disk.
    """
    from infra.database import write_transaction

    run_id, _attempt = case["runs"][node]
    with write_transaction(case["db"], scope="test_report") as connection:
        done = step_script_runs.end(
            connection, run_id, NOW,
            verdict=None if verdict is None else {"result": verdict, "findings": findings, "version": version},
            cause=cause, package_wide=package_wide,
        )
    assert done is True


def another_queued_step(db, reviewer):
    """A second script-settled review from the same author and script, returned and queued."""
    plan, _phase, steps = run(db, [TWO[0], {**TWO[1], "settle": SETTLE}])
    build_done(db, plan.id, steps["build"])
    hand(db, steps["review"], reviewer, version="v1")
    submitted, _leaf = submit(db, reviewer, verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert steps["review"] in harvest(db)
    return plan.id, steps["review"]


def owner_notices(db):
    """Every package-owner notice sent, with the thread it reached.

    A script's trouble reaches its owner through ``automation.public.wake_owner``,
    the one place that does it, so the notice is an event wake rather than a plan wake.
    """
    return [
        (str(row["thread_id"]), str(row["content"])) for row in db.execute(
            """SELECT thread_id, content FROM messages
               WHERE json_extract(metadata,'$.event_type')='script.steps_held' ORDER BY rowid""",
        )
    ]


def settled_outcomes(db, step):
    """The step's settle outcomes, oldest first."""
    return [
        json.loads(row["payload_json"])["outcome"] for row in db.execute(
            "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=? ORDER BY rowid",
            (step, script.SETTLED),
        ).fetchall()
    ]


def author_notes(db, step):
    """What the author was told about this step in a return wake, oldest first."""
    return [
        str(row["content"]) for row in db.execute(
            """SELECT content FROM messages WHERE thread_id=? AND id LIKE 'plan-wake:child_returned:%'
               AND json_extract(metadata,'$.node_id')=? ORDER BY rowid""",
            ("parent", step),
        )
    ]


async def test_a_no_result_wakes_the_author_once_with_the_two_ways_on(queued, monkeypatch):
    """The author is told their script said nothing: once per attempt, with what to do next."""
    await drive(queued, monkeypatch, stdout="")     # the script printed nothing: no_verdict

    notes = author_notes(queued["db"], queued["step"])
    assert len(notes) == 1, notes
    assert SETTLE in notes[0] and "no_verdict" in notes[0], notes[0]
    assert "version=<commit or revision>" in notes[0] and "ask the person" in notes[0], notes[0]
    assert owner_notices(queued["db"]) == []        # one step and its own cause: nobody else's business

    # A second report cannot tell them again either way: a repeat of the reported run writes
    # nothing, and a different run for the same attempt has no pending settle left to report
    # against - the no result cleared it. Only a new attempt can speak, and its wake carries
    # the attempt in its identity.
    from infra.database import write_transaction

    with write_transaction(queued["db"], scope="test_rereport") as connection:
        again = step_script_runs.end(connection, queued["run_id"], NOW, verdict=None, cause="no_verdict")

    assert again is False
    assert len(author_notes(queued["db"], queued["step"])) == 1
    wake_ids = [
        str(row["id"]) for row in queued["db"].execute(
            "SELECT id FROM messages WHERE json_extract(metadata,'$.node_id')=? AND id LIKE ?",
            (queued["step"], "plan-wake:child_returned:%"),
        ).fetchall()
    ]
    assert [wake_id for wake_id in wake_ids if wake_id.endswith(":a1")] == wake_ids, wake_ids


async def test_a_package_wide_cause_tells_the_scripts_owner_once_and_the_author_too(queued, monkeypatch):
    """A script changed on disk stops every review it settles: its owner is told, and so is the author."""
    queued["path"].write_text("print('rewritten after the run was queued')")

    await drive(queued, monkeypatch)

    cause = f"script_changed:{queued['schedule'].id}"
    assert service._node_row(queued["db"], queued["step"])["state"] == "review_requested"
    (notice,) = owner_notices(queued["db"])
    assert notice[0] == COORDINATOR, notice
    assert SETTLE in notice[1] and cause in notice[1], notice[1]
    assert "1 review step" in notice[1], notice[1]
    (note,) = author_notes(queued["db"], queued["step"])
    assert cause in note and COORDINATOR in note and "has been told" in note, note
    assert "ask the person" in note, note


async def test_one_package_wide_cause_is_told_once_and_again_after_a_settled_run(queued):
    """Two steps on one broken cause are one notice; a run that settles a step reopens it.

    The reopen is walked the way the notice tells an author to act: their step goes to a
    fresh reviewer with a version, the return queues a new attempt, and that attempt's run
    reports the same cause - now holding two steps, since the other is held still.
    """
    plan_a = service._node_row(queued["db"], queued["step"])["plan_id"]
    _plan_b, step_b = another_queued_step(queued["db"], "reviewer2")
    _plan_c, step_c = another_queued_step(queued["db"], "reviewer3")
    queued["runs"] = queued_runs(queued["db"])
    assert len(queued["runs"]) == 3, queued["runs"]

    report(queued, queued["step"], cause=CAUSE, package_wide=True)
    report(queued, step_b, cause=CAUSE, package_wide=True)

    assert len(owner_notices(queued["db"])) == 1, owner_notices(queued["db"])
    assert "1 review step" in owner_notices(queued["db"])[0][1], owner_notices(queued["db"])
    assert len(author_notes(queued["db"], queued["step"])) == 1
    assert len(author_notes(queued["db"], step_b)) == 1

    report(queued, step_c, verdict="pass")          # a run of that script settles a step
    assert service._node_row(queued["db"], step_c)["state"] == "accepted"
    assert author_notes(queued["db"], step_c) == []     # its author heard the pass, not a no-result

    thread(queued["db"], "reviewer4")
    replace = act(
        queued["db"], plan_a, "replace_spawned_thread", queued["step"],
        spawned_thread_id="reviewer4", version="v2",
    )
    assert isinstance(replace, dict), replace
    submitted, _leaf = submit(queued["db"], "reviewer4", verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert queued["step"] in harvest(queued["db"])      # the new attempt is queued
    queued["runs"] = queued_runs(queued["db"])

    report(queued, queued["step"], cause=CAUSE, package_wide=True)

    notices = owner_notices(queued["db"])
    assert len(notices) == 2, notices
    assert all(thread == COORDINATOR for thread, _line in notices), notices
    assert "2 review step" in notices[1][1], notices[1]
    assert len(author_notes(queued["db"], queued["step"])) == 2   # once per attempt
    assert len(author_notes(queued["db"], step_b)) == 1           # the held step heard once


def test_a_steps_own_cause_never_counts_toward_a_package_wide_one(queued):
    """Only package-wide reports hold a script's steps: a step-specific one with the same words doesn't."""
    _plan_b, step_b = another_queued_step(queued["db"], "reviewer2")
    queued["runs"] = queued_runs(queued["db"])

    report(queued, queued["step"], cause=CAUSE, package_wide=False)
    assert owner_notices(queued["db"]) == []

    report(queued, step_b, cause=CAUSE, package_wide=True)
    (notice,) = owner_notices(queued["db"])
    assert "holding 1 review step" in notice[1], notice[1]


async def test_a_run_of_an_attempt_the_step_moved_past_settles_nothing(queued, monkeypatch):
    """Re-handing the step while its run is queued makes that run stale news.

    The author moves the step to a fresh reviewer on version v2 while attempt a1's run is
    queued. a1's run then reports a pass for v1: the step is waiting on reviewer4 by then,
    so accepting on that report would settle a version nobody reviewed and strand the
    review actually running. The newer attempt still settles the step from its own run.
    """
    db, step = queued["db"], queued["step"]
    plan = service._node_row(db, step)["plan_id"]
    thread(db, "reviewer4")
    replaced = act(
        db, plan, "replace_spawned_thread", step, spawned_thread_id="reviewer4", version="v2",
    )
    assert isinstance(replaced, dict), replaced

    queued["runs"] = queued_runs(db)
    report(queued, step, verdict="pass", version="v1")

    assert service._node_row(db, step)["state"] != "accepted"
    assert settled_outcomes(db, step) == ["superseded"]
    assert author_notes(db, step) == []        # nothing here is the author's to act on

    assert isinstance(submit(db, "reviewer4", verdict="pass")[0], dict)
    assert step in harvest(db)                 # the v2 attempt is queued on its own run
    queued["runs"] = queued_runs(db)
    queued["run_id"] = queued["runs"][step][0]
    await drive(queued, monkeypatch, stdout=line(version="v2"))

    assert service._node_row(db, step)["state"] == "accepted"
    assert settled_outcomes(db, step) == ["superseded", "accepted"]


async def test_a_report_on_a_step_that_settled_without_it_moves_nothing(queued, monkeypatch):
    """A step closed while its run is queued takes that report without an exception.

    Before the guard that report raised inside its own settle write, which rolled the whole
    run record back: the run stayed running, the next claim ended it as lost, and its
    author was woken with a no-result about a step that was already accepted. Now the run
    ends as it ran, the outcome is recorded as superseded, and nobody is told.

    The step is settled by the person's own hand: an agent may not close a step its settle
    script settles, which is what the step's author trying to accept would show.
    """
    db, step = queued["db"], queued["step"]
    plan = service._node_row(db, step)["plan_id"]
    accepted = act(db, plan, "accept", step, user=True, **ACCEPT)
    assert isinstance(accepted, dict), accepted

    await drive(queued, monkeypatch, stdout=line())      # the real runner reports its pass

    assert service._node_row(db, step)["state"] == "accepted"
    assert run_state(queued) == ("ended", None)          # ended as run, not lost as stopped
    assert settled_outcomes(db, step) == ["superseded"]
    assert author_notes(db, step) == []


async def test_a_no_result_is_stored_under_its_event_name_not_its_sentence(queued, monkeypatch):
    """The event name is stored data, so the author's sentence must not share it.

    One constant held both, every reader agreed with itself, and the sentence went into
    plan_node_events.event - where changing it back after a release needs a migration -
    while the rows written earlier under the real name stopped being recognised as outcomes.
    """
    await drive(queued, monkeypatch, stdout="")

    assert script.NO_RESULT == "review_no_result"
    names = [
        str(row["event"]) for row in queued["db"].execute(
            "SELECT event FROM plan_node_events WHERE node_id=?", (queued["step"],),
        ).fetchall()
    ]
    assert "review_no_result" in names, names
    assert not [name for name in names if "[CORSIA plan]" in name], names


async def test_a_verdict_with_no_findings_is_told_as_that_and_not_as_a_stop(queued, monkeypatch):
    """A verdict line with nothing in its findings is its own cause, not a stopped run.

    The findings are what the author acts on, and a pass with none settles nothing; the
    author needs to hear which, because "stopped" sends them to look at the script instead
    of at what it reported.
    """
    await drive(queued, monkeypatch, stdout=line("pass", "   "))

    assert service._node_row(queued["db"], queued["step"])["state"] == "review_requested"
    assert run_state(queued) == ("ended", "findings_empty")
    (note,) = author_notes(queued["db"], queued["step"])
    assert SETTLE in note and "findings_empty" in note, note
    assert "stopped" not in note, note
    assert owner_notices(queued["db"]) == []        # the run finished: the script is not broken for everyone


async def test_a_workspace_step_finds_the_script_its_workspace_coordinator_registered(workspace_queued, monkeypatch):
    """A step whose author has no project is settled by the script the workspace registered.

    The scope's stored token is not the name the conductor surface resolves, so asking with
    it found no coordinator, matched no registration, and left every workspace step with an
    unregistered script.
    """
    handed = await drive(workspace_queued, monkeypatch, stdout=line())

    assert service._node_row(workspace_queued["db"], workspace_queued["step"])["state"] == "accepted"
    assert run_state(workspace_queued) == ("ended", None)
    assert workspace_queued["db"].execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE event=?", (script.NO_RESULT,),
    ).fetchone()[0] == 0


async def test_a_workspace_cause_reaches_the_workspace_coordinator_with_its_step_count(workspace_queued, monkeypatch):
    """The owner notice reads a workspace author's outcomes, whose project id is NULL.

    Compared with ``=`` the count of held steps was always nil and the cause never looked
    open, so the one notice a broken script owes its owner was wrong about what it held.
    """
    workspace_queued["path"].write_text("print('rewritten after the run was queued')")

    await drive(workspace_queued, monkeypatch)

    cause = f"script_changed:{workspace_queued['schedule'].id}"
    (notice,) = owner_notices(workspace_queued["db"])
    assert notice[0] == WORKSPACE_COORDINATOR, notice
    assert SETTLE in notice[1] and cause in notice[1], notice[1]
    assert "1 review step" in notice[1], notice[1]


def test_a_superseded_report_neither_closes_an_open_cause_nor_changes_what_it_holds(queued):
    """A late report for an attempt the step moved past says nothing about the script.

    Recorded as settled it would read as the script working again: the cause would close, the
    held count would drop, and the next step to hit the same cause would be told as if the
    break had just opened - a second notice for one broken script.
    """
    db, step = queued["db"], queued["step"]
    report({"db": db, "runs": queued_runs(db)}, step, cause=CAUSE, package_wide=True)
    (first,) = owner_notices(db)
    assert "1 review step" in first[1], first[1]

    script.record_pending_settle(
        db, node_id=step, attempt_id="a2", reviewer_thread_id="reviewer", version="v1",
    )
    plan_id = service._node_row(db, step)["plan_id"]
    assert isinstance(act(db, plan_id, "accept", step, user=True, **ACCEPT), dict)
    assert script.settle_step_from_script(
        db, node_id=step, attempt_id="a2", run_id="run-late", verdict="pass",
        findings="Totals off for refunds.", version="v1",
    ) == script.SUPERSEDED

    from plans import settle_notices

    assert settle_notices._cause_state(
        db, name=SETTLE, project_id="project-1", cause=CAUSE,
    ) == (1, 0, True)

    _plan2, second = another_queued_step(db, "reviewer2")
    report({"db": db, "runs": queued_runs(db)}, second, cause=CAUSE, package_wide=True)

    # One notice for the cause, and its count is the one it first sent: the steps that join an
    # open cause afterwards are not announced again.
    assert owner_notices(db) == [first]


def test_a_script_registered_after_the_first_report_is_still_told(queued, monkeypatch):
    """A report that found no owner told nobody, so it does not count as having told.

    Counting reports rather than notices left an owner who registered the script later never
    hearing about a cause that was still open in front of them.
    """
    db, step = queued["db"], queued["step"]
    registered = {"owner": None}
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: registered["owner"])
    db.execute("UPDATE automation_schedules SET state='paused' WHERE id=?", (queued["schedule"].id,))

    report({"db": db, "runs": queued_runs(db)}, step, cause=CAUSE, package_wide=True)
    assert owner_notices(db) == []                      # nobody owned the script yet: nothing was sent

    registered["owner"] = COORDINATOR                   # the scope coordinator registers it from now on
    db.execute("UPDATE automation_schedules SET state='active' WHERE id=?", (queued["schedule"].id,))

    _plan2, second = another_queued_step(db, "reviewer2")
    report({"db": db, "runs": queued_runs(db)}, second, cause=CAUSE, package_wide=True)

    (notice,) = owner_notices(db)
    assert notice[0] == COORDINATOR, notice
    assert SETTLE in notice[1] and CAUSE in notice[1], notice[1]
