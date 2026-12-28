"""The script a harvest queued settles the review it was queued for.

Nothing here stands in for the platform: the workflow run, the hand-over, the
reviewer's return, the harvest, the queue, the runner's claim and its settle are
the real ones. Only the sandbox is answered with a canned result - a trivial
script standing in for a real one - because what the settle turns on is the
reading the runner took, not how the script was executed.
"""

import json
from datetime import datetime, timedelta, timezone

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
#: What the harvest hands the script: the reviewer's verdict and findings, the version, and
#: the reviewer with what its calls ran on (none recorded unless a test writes usage rows).
STDIN = {
    "verdict": "pass", "findings": FINDINGS, "version": "v1",
    "reviewer": {"thread_id": "reviewer", "ran_on": []},
}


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


def _usage(db, at, model, effort, turn="turn-1"):
    """One ledger row for the reviewer: a call it ran on ``model`` at ``effort``.

    ``turn`` None is a side run on its thread (a checkpoint or its title), which writes no turn.
    """
    source = "conversation" if turn else "checkpoint"
    db.execute(
        "INSERT INTO llm_usage (id,thread_id,turn_id,model,created_at,reasoning_effort,source)"
        " VALUES (?,?,?,?,?,?,?)",
        (f"u-{at.isoformat()}-{model}", "reviewer", turn, model, at.isoformat(), effort, source),
    )


@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        (
            [("claude-code/opus", "high"), ("claude-code/opus", "high")],
            [{"model": "claude-code/opus", "effort": "high"}],
        ),
        (
            [("claude-code/opus", "high"), ("claude-code/sonnet", None), ("claude-code/opus", "high")],
            [
                {"model": "claude-code/opus", "effort": "high"},
                {"model": "claude-code/sonnet", "effort": None},
            ],
        ),
        ([("claude-code/opus", "")], [{"model": "claude-code/opus", "effort": None}]),
        (
            [("claude-code/opus", "high"), ("claude-code/sonnet", None, None)],
            [{"model": "claude-code/opus", "effort": "high"}],
        ),
        ([], []),
    ],
    ids=[
        "one-model-and-effort", "switched-mid-review", "effort-not-known",
        "side-run-not-the-review", "nothing-recorded",
    ],
)
def test_the_script_reads_what_the_review_ran_on(db, tmp_path, monkeypatch, calls, expected):
    """The script gets every model and effort the reviewer's calls ran on since this hand-over.

    Read from the usage ledger, never from the reviewer's saved thread setting (here set to
    ``xhigh``, which no call ran on) nor from what it wrote. A call before the hand-over is
    not this review's, nor is a side run on its thread (a checkpoint), which writes no turn;
    a pair used twice is listed once, in the order first used; an effort the call could not
    know is null, and no recorded call is an empty list.
    """
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: COORDINATOR)
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: COORDINATOR)
    _only_the_sandbox_is_faked(monkeypatch)
    thread(db, COORDINATOR, spawned_by=None)
    thread(db, "reviewer", model="claude-code/opus")
    db.execute("UPDATE threads SET reasoning_effort='xhigh' WHERE id='reviewer'")
    _usage(db, datetime(2000, 1, 1), "claude-code/haiku", "low")
    db.commit()
    path = tmp_path / "check_totals.py"
    path.write_text("print('the totals are right')")
    store.create_script(
        COORDINATOR, "project-1", script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name=SETTLE,
    )
    plan, _phase, steps = run(db, [TWO[0], {**TWO[1], "settle": SETTLE}])
    build_done(db, plan.id, steps["build"])
    hand(db, steps["review"], "reviewer", version="v1")
    after = datetime.now(timezone.utc).replace(tzinfo=None)
    for seconds, call in enumerate(calls, start=1):
        _usage(db, after + timedelta(seconds=seconds), *call)
    db.commit()
    submitted, _leaf = submit(db, "reviewer", verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert steps["review"] in harvest(db)

    handed = json.loads(db.execute("SELECT stdin FROM step_script_runs").fetchone()["stdin"])
    assert handed == {**STDIN, "reviewer": {"thread_id": "reviewer", "ran_on": expected}}


async def drive(case, monkeypatch, *, stdout="", code=0, timed_out=False, during=None):
    """Run the queued script through the real claim and runner; the sandbox alone answers canned.

    ``during`` runs while the script does: after its claim and before its report.
    """
    seen = {}

    async def sandbox(thread_id, project, path, **kwargs):
        seen.update(kwargs, thread_id=thread_id, project=project, path=path)
        if during is not None:
            during()
        return ScriptRun(code, stdout.encode(), b"", timed_out)

    monkeypatch.setattr(script_runner, "run_script", sandbox)
    claims = step_script_runs.claim(NOW, 1, set(), case["db"])
    assert [row.run_id for _, row in claims] == [case["run_id"]]
    await script_runner.run_claimed(claims[0][0], NOW, db=case["db"], step_run=claims[0][1])
    return seen


def run_ended(case) -> bool:
    """A settled run leaves no row: its outcome and cause live on the plan's events."""
    return case["db"].execute("SELECT 1 FROM step_script_runs").fetchone() is None


async def test_the_scripts_pass_accepts_the_step_and_ends_the_run(queued, monkeypatch):
    handed = await drive(queued, monkeypatch, stdout=line())

    assert handed["stdin"] == json.dumps(STDIN).encode()
    assert handed["run_id"] == queued["run_id"] and handed["path"] == queued["path"]
    assert service._node_row(queued["db"], queued["step"])["state"] == "accepted"
    assert run_ended(queued)
    assert ended(queued["db"], queued["phase"])[0]["outcome"] == "completed"
    assert wakes(queued["db"], "review_passed")
    assert not wakes(queued["db"], "review_failed")


async def test_the_scripts_fail_sends_the_step_back_with_its_findings(queued, monkeypatch):
    await drive(queued, monkeypatch, stdout=line("fail", "Totals off for refunds."))

    step = service._node_row(queued["db"], queued["step"])
    assert step["state"] == "closed"
    (revision,) = revision_of(queued["db"], queued["step"])
    assert revision["workflow_step"] == "review"
    assert run_ended(queued)
    # The author's wake carries the script's findings, not just the fact of the fail.
    assert "Totals off for refunds." in " ".join(wakes(queued["db"], "review_failed"))
    assert not wakes(queued["db"], "review_passed")


async def test_work_that_moved_since_the_review_settles_stale(queued, monkeypatch):
    """The step goes back not started, and its author is told once how to restart the review (#4917)."""
    returned = author_notes(queued["db"], queued["step"])
    await drive(queued, monkeypatch, stdout=line(version="v2"))

    assert service._node_row(queued["db"], queued["step"])["state"] == "closed"
    (revision,) = revision_of(queued["db"], queued["step"])
    assert run_ended(queued)
    (note,) = wakes(queued["db"], "review_moved_on")
    assert "sent back, not failed" in note, note
    assert author_notes(queued["db"], queued["step"]) == returned, "nothing came back for a verdict"
    assert (
        f"delegate_send(thread_id=reviewer, plan_node_id={revision['id']}, version=<commit or revision>"
    ) in note, note
    assert not wakes(queued["db"], "review_failed")
    (settled,) = queued["db"].execute(
        "SELECT payload_json FROM plan_node_events WHERE event=?", (script.SETTLED,),
    ).fetchall()
    assert json.loads(settled["payload_json"])["outcome"] == "stale"


@pytest.mark.parametrize("stdout,cause", [
    ("", "no_verdict"),                              # said nothing
    ("the totals are right\n", "unreadable output: line 1: not a JSON object"),   # a failed run, not a crash
    (line() + "\ndebug: done\n", "unreadable output: line 2: not a JSON object"),  # the verdict beside it is unused
    ("x" * (64 * 1024 + 1), "printed more than 64 KB; print only readings"),  # any other failed run: its own reason
    (line() + "\n" + line(), "no_verdict"),          # two of them: which one is the verdict?
    ('{"verdict": {"result": "pass"}}', "no_verdict"),                # no version to check
    ('{"verdict": {"result": "maybe", "version": "v1"}}', "no_verdict"),   # not a verdict word
    ('{"verdict": {"result": "pass", "findings": "   ", "version": "v1"}}', "findings_empty"),  # says nothing
])
async def test_no_readable_verdict_leaves_the_step_in_review(queued, monkeypatch, stdout, cause):
    await drive(queued, monkeypatch, stdout=stdout)

    assert service._node_row(queued["db"], queued["step"])["state"] == "review_requested"
    assert run_ended(queued)
    (event,) = queued["db"].execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=?",
        (queued["step"], script.NO_RESULT),
    ).fetchall()
    assert json.loads(event["payload_json"])["cause"] == cause
    assert f"produced no result ({cause})" in author_notes(queued["db"], queued["step"])[0]
    assert script._pending(queued["db"], queued["step"], "a1") is None
    assert not wakes(queued["db"], "review_passed")


async def test_a_second_report_of_the_same_run_changes_nothing(queued, monkeypatch):
    from infra.database import write_transaction

    await drive(queued, monkeypatch, stdout=line())
    events = queued["db"].execute("SELECT COUNT(*) FROM plan_node_events").fetchone()[0]

    with write_transaction(queued["db"], scope="test_rereport") as connection:
        again = step_script_runs.end(
            connection, queued["run_id"], verdict={"result": "fail", "findings": "later", "version": "v1"},
        )

    assert again is False
    assert queued["db"].execute("SELECT COUNT(*) FROM plan_node_events").fetchone()[0] == events
    assert service._node_row(queued["db"], queued["step"])["state"] == "accepted"


# --- a run that brought no verdict tells someone -----------------------------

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
            connection, run_id,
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


def owner_wakes(db):
    """Every wake a script's trouble sent its owner, with the thread it reached.

    It reaches its owner through ``automation.public.wake_owner``, the one place that does
    it, so it is an event wake rather than a plan wake.
    """
    return [
        (str(row["thread_id"]), json.loads(row["metadata"])["event_type"]) for row in db.execute(
            """SELECT thread_id, metadata FROM messages
               WHERE json_extract(metadata,'$.event_type') LIKE 'script.%' ORDER BY rowid""",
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
    assert owner_wakes(queued["db"]) == []        # one step and its own cause: nobody else's business

    # A second report cannot tell them again either way: a repeat of the reported run writes
    # nothing, and a different run for the same attempt has no pending settle left to report
    # against - the no result cleared it. Only a new attempt can speak, and its wake carries
    # the attempt in its identity.
    from infra.database import write_transaction

    with write_transaction(queued["db"], scope="test_rereport") as connection:
        again = step_script_runs.end(connection, queued["run_id"], verdict=None, cause="no_verdict")

    assert again is False
    assert len(author_notes(queued["db"], queued["step"])) == 1
    wake_ids = [
        str(row["id"]) for row in queued["db"].execute(
            "SELECT id FROM messages WHERE json_extract(metadata,'$.node_id')=? AND id LIKE ?",
            (queued["step"], "plan-wake:child_returned:%"),
        ).fetchall()
    ]
    assert [wake_id for wake_id in wake_ids if wake_id.endswith(":a1")] == wake_ids, wake_ids


def hold(db, step, kind):
    """Stop the step as a pause or a question for the person does; the hold's id."""
    from infra.database import write_transaction
    from plans import holds

    with write_transaction(db, scope="test_hold") as connection:
        placed = {
            "expected_revision": service._node_row(connection, step)["revision"],
            "actor_id": None, "provenance": "test", "db": connection,
        }
        if kind == "paused":
            holds.pause(step, "Wait for the new figures", **placed)
        else:
            holds.block(
                step, reason_key="question", reason="Which figures?", owner_kind="user", owner_id=None, **placed,
            )
        return str(holds.active_holds(step, db=connection)[0]["id"])


@pytest.mark.parametrize(("kind", "reason"), [
    ("paused", "acceptance has an unresolved pause hold"),
    ("blocked", "acceptance has an unresolved blocker"),
])
async def test_a_pass_refused_by_a_hold_tells_the_author_and_the_step_settles_later(
    queued, monkeypatch, kind, reason,
):
    """A hold lands while the script runs, so the plan refuses its pass.

    The held step is the author's only work, so nothing else would tell them. The run ends
    once with the plan's reason, and handing the step over again after the hold settles it.
    """
    from infra.database import write_transaction
    from plans import holds

    db, step = queued["db"], queued["step"]
    placed, before = [], []

    def events():
        rows = db.execute("SELECT event FROM plan_node_events WHERE node_id=? ORDER BY rowid", (step,))
        return [row["event"] for row in rows]

    def during():
        placed.append(hold(db, step, kind))
        before.extend(events())

    await drive(queued, monkeypatch, stdout=line(), during=during)

    assert run_ended(queued)
    assert service._node_row(db, step)["state"] == "review_requested"
    assert settled_outcomes(db, step) == []
    (note,) = author_notes(db, step)
    assert f"gave a pass, but the plan refused it: {reason}. " in note, note
    assert "produced no result" not in note, note
    assert "version=<commit or revision>" in note, note
    # Nothing of the refused settle is left behind: no "Accepted" on the step's record, no word of a pass.
    assert events() == [*before, script.NO_RESULT]
    assert not wakes(db, "review_passed")
    assert step_script_runs.claim(NOW, 1, set(), db) == []      # nor a run to end as stopped
    assert author_notes(db, step) == [note]

    with write_transaction(db, scope="test_clear") as connection:
        holds.clear(
            step, placed[0], expected_kind=kind, actor_id=None, provenance="test", db=connection,
            expected_revision=service._node_row(connection, step)["revision"],
        )
    thread(db, "reviewer4")
    again = act(
        db, service._node_row(db, step)["plan_id"], "replace_spawned_thread", step,
        spawned_thread_id="reviewer4", version="v1",
    )
    assert isinstance(again, dict), again
    assert isinstance(submit(db, "reviewer4", verdict="pass")[0], dict)
    assert step in harvest(db)
    queued["run_id"] = queued_runs(db)[step][0]
    await drive(queued, monkeypatch, stdout=line())

    assert service._node_row(db, step)["state"] == "accepted"
    assert settled_outcomes(db, step) == ["accepted"]


@pytest.mark.parametrize("kind", ["paused", "blocked"])
async def test_a_script_that_says_nothing_on_a_held_step_still_tells_the_author(queued, monkeypatch, kind):
    db, step = queued["db"], queued["step"]

    await drive(queued, monkeypatch, stdout="", during=lambda: hold(db, step, kind))

    assert run_ended(queued)
    (note,) = author_notes(db, step)
    assert "produced no result" in note, note


@pytest.mark.parametrize("stdout", [line(), ""], ids=["refused", "no_result"])
async def test_handing_a_held_step_to_another_reviewer_drops_the_notice_about_the_last(queued, monkeypatch, stdout):
    """A notice still queued by then would start the author to hand over a review already running."""
    from plans import wake_currency

    db, step = queued["db"], queued["step"]
    await drive(queued, monkeypatch, stdout=stdout, during=lambda: hold(db, step, "paused"))
    (row,) = db.execute(
        "SELECT continuation_condition FROM messages WHERE json_extract(metadata,'$.node_id')=? AND id LIKE ?",
        (step, "plan-wake:child_returned:%"),
    ).fetchall()
    condition = json.loads(row["continuation_condition"])
    assert wake_currency.is_current("parent", condition, db=db)

    thread(db, "reviewer4")
    replaced = act(
        db, service._node_row(db, step)["plan_id"], "replace_spawned_thread", step,
        spawned_thread_id="reviewer4", version="v1",
    )
    assert isinstance(replaced, dict), replaced

    assert not wake_currency.is_current("parent", condition, db=db)


async def test_a_refused_send_back_of_changed_work_ends_its_run_and_tells_the_author(queued, monkeypatch):
    """The send-back is undone whole when the plan refuses it part-way, what it left for after the commit included."""
    from infra import write_effects
    from plans import rejection

    db, step = queued["db"], queued["step"]
    reject = rejection.reject_submission
    ran = []

    def refuse_after_writing(*args, **kwargs):
        reject(*args, **kwargs)
        write_effects.after_commit(kwargs["db"], lambda: ran.append("send-back"))
        raise service.PlanError("the plan is being rearranged")

    monkeypatch.setattr(rejection, "reject_submission", refuse_after_writing)

    await drive(queued, monkeypatch, stdout=line(version="v2"))

    assert run_ended(queued)
    assert service._node_row(db, step)["state"] == "review_requested"
    assert not wakes(db, "review_moved_on")
    assert ran == []
    (note,) = author_notes(db, step)
    assert "but the plan refused it: the plan is being rearranged. " in note, note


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
    assert run_ended(queued)          # ended as run, not lost as stopped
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
    assert run_ended(queued)
    (note,) = author_notes(queued["db"], queued["step"])
    assert SETTLE in note and "findings_empty" in note, note
    assert "stopped" not in note, note
    assert owner_wakes(queued["db"]) == []        # the run finished: the script is not broken for everyone


async def test_a_workspace_step_finds_the_script_its_workspace_coordinator_registered(workspace_queued, monkeypatch):
    """A step whose author has no project is settled by the script the workspace registered.

    The scope's stored token is not the name the conductor surface resolves, so asking with
    it found no coordinator, matched no registration, and left every workspace step with an
    unregistered script.
    """
    handed = await drive(workspace_queued, monkeypatch, stdout=line())

    assert service._node_row(workspace_queued["db"], workspace_queued["step"])["state"] == "accepted"
    assert run_ended(workspace_queued)
    assert workspace_queued["db"].execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE event=?", (script.NO_RESULT,),
    ).fetchone()[0] == 0


@pytest.fixture
def driven(monkeypatch):
    """The owners the runner drove after a settle that woke them."""
    owners = []

    async def drive_owner(thread_id):
        owners.append(thread_id)

    monkeypatch.setattr(script_runner, "_drive_owner", drive_owner)
    return owners


async def test_a_step_run_stopped_for_a_changed_script_wakes_its_owner_once(queued, monkeypatch, driven):
    """A script changed on disk stops its runs: its owner hears it once, the author hears who owns the fix."""
    _plan_b, step_b = another_queued_step(queued["db"], "reviewer2")
    queued["path"].write_text("print('rewritten after the run was queued')")

    await drive(queued, monkeypatch)

    cause = f"script_changed:{queued['schedule'].id}"
    assert owner_wakes(queued["db"]) == [(COORDINATOR, "script.hash_mismatch")]
    assert driven == [COORDINATOR]
    (note,) = author_notes(queued["db"], queued["step"])
    assert cause in note and f"{COORDINATOR}'s to fix" in note and "ask the person" in note, note

    # The script is stopped now: the second queued run ends at claim and tells the owner nothing more.
    assert step_script_runs.claim(NOW, 1, set(), queued["db"]) == []
    assert owner_wakes(queued["db"]) == [(COORDINATOR, "script.hash_mismatch")]
    assert run_ended(queued)
    (second,) = author_notes(queued["db"], step_b)
    assert f"script_refused:{queued['schedule'].id}" in second, second


async def test_a_step_run_that_could_not_start_wakes_its_owner(queued, monkeypatch, driven):
    """A sandbox that will not start fails every run alike, and nothing else tells the owner."""
    async def refuse(*args, **kwargs):
        raise script_runner.ScriptSandboxError("no sandbox")

    monkeypatch.setattr(script_runner, "run_script", refuse)
    (claim,) = step_script_runs.claim(NOW, 1, set(), queued["db"])
    await script_runner.run_claimed(claim[0], NOW, db=queued["db"], step_run=claim[1])

    assert owner_wakes(queued["db"]) == [(COORDINATOR, "script.error")]
    assert driven == [COORDINATOR]
    (note,) = author_notes(queued["db"], queued["step"])
    assert f"script_refused:{queued['schedule'].id}" in note, note


@pytest.mark.parametrize("stdout,code", [("", 0), ("not a verdict\n", 0), (line(), 1)])
async def test_a_step_run_that_fails_for_its_own_reasons_does_not_wake_the_owner(
    queued, monkeypatch, driven, stdout, code,
):
    """A bad verdict or a non-zero exit is the step author's to act on, not a break in the script."""
    await drive(queued, monkeypatch, stdout=stdout, code=code)

    assert owner_wakes(queued["db"]) == []
    assert driven == []
    assert len(author_notes(queued["db"], queued["step"])) == 1


@pytest.mark.parametrize("report", [
    pytest.param({"stdout": line()}, id="passed"),
    pytest.param({"stdout": line("fail", "Totals off for refunds.")}, id="sent-back"),
    pytest.param({"stdout": ""}, id="no-verdict"),
    pytest.param({"stdout": line(version="v2")}, id="work-moved-on"),
])
async def test_an_idle_authors_turn_starts_once_the_script_settles(queued, monkeypatch, report):
    """However the script settles the review, its idle author is driven, once (#4757)."""
    import asyncio

    from infra import app_loop

    driven = []

    async def drive_thread(thread_id, *args, **kwargs):
        driven.append(thread_id)

    monkeypatch.setattr("infra.thread_execution.drive_thread", drive_thread)
    app_loop.capture(asyncio.get_running_loop())
    try:
        await drive(queued, monkeypatch, **report)
        for _ in range(20):
            await asyncio.sleep(0.01)
    finally:
        app_loop.clear()

    assert driven == ["parent"]


@pytest.fixture
def handed(queued, monkeypatch):
    """Each drive handed to the application loop: whether the settlement's write was still open at that moment.

    Read when the drive is handed over, not when it runs: here the settlement holds the loop's own thread, so
    even a drive handed over too early could only run after the write.
    """
    seen: list[bool] = []

    def submit(coroutine):
        if coroutine.__name__ == "drive_threads":
            seen.append(queued["db"].in_transaction)
        coroutine.close()

    monkeypatch.setattr("infra.app_loop.submit", submit)
    return seen


def test_the_author_is_driven_only_once_the_settlement_has_committed(queued, handed):
    from infra.database import write_transaction

    with write_transaction(queued["db"], scope="test_settle") as connection:
        assert step_script_runs.end(
            connection, queued["run_id"], verdict={"result": "pass", "findings": FINDINGS, "version": "v1"},
        )
        assert handed == []

    assert handed == [False]


def test_a_settlement_that_rolls_back_drives_nobody(queued, handed):
    from infra.database import write_transaction

    with pytest.raises(RuntimeError, match="undone"):
        with write_transaction(queued["db"], scope="test_settle") as connection:
            assert step_script_runs.end(
                connection, queued["run_id"], verdict={"result": "pass", "findings": FINDINGS, "version": "v1"},
            )
            raise RuntimeError("undone")

    assert handed == []
    assert service._node_row(queued["db"], queued["step"])["state"] == "review_requested"
    assert not wakes(queued["db"], "review_passed")
