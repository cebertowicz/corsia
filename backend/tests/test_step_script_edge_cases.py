"""Admission, refusal and recovery for step script runs."""

import pytest

from automation import public, script_runner, step_script_runs
from automation import script_schedules as store
from automation.script_sandbox import ScriptRun, ScriptSandboxError
from automation.script_readings import build_report
from tools import automations

from test_step_script_runs import NOW, setup_run  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,cause", [("changed", "script_changed"), ("refused", "script_refused")])
async def test_start_failures(setup_run, monkeypatch, failure, cause):
    db, path, schedule, run_id, calls = setup_run
    if failure == "changed":
        path.write_text("changed")
    async def run(*args, **kwargs):
        raise ScriptSandboxError("refused")
    monkeypatch.setattr(script_runner, "run_script", run)
    async def db_call(owned, fn, *args, **kwargs):
        return fn(*args, **kwargs)
    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", db_call)
    async def admit(schedule, report, *args, **kwargs):
        return report
    monkeypatch.setattr(script_runner.script_event_lines, "admit_events", admit)
    claimed = step_script_runs.claim(NOW, 1, set(), db)
    await script_runner.run_claimed(schedule, NOW, db=db, step_run=claimed[0][1])
    assert calls == [dict(node_id="node", attempt_id="attempt", run_id=run_id, verdict=None,
                          findings=None, version=None, cause=f"{cause}:{schedule.id}", package_wide=True)]


def test_verdict_line_is_ignored_by_non_step_runs(setup_run):
    _, _, schedule, _, _ = setup_run
    run = ScriptRun(0, b'{"verdict":{"result":"pass","findings":"","version":"v"}}', b"", False)
    report = build_report(schedule, run, run_id="run")
    assert report.status == "ok"
    assert len(report.measure_refusals) == 1
    assert report.verdict is None


@pytest.mark.parametrize("missing", [False, True])
def test_missing_schedule_and_script_claim(setup_run, missing):
    db, _, schedule, run_id, calls = setup_run
    if missing:
        db.execute("DELETE FROM automation_schedules WHERE id = ?", (schedule.id,))
    else:
        db.execute("UPDATE automation_schedules SET state = 'cancelled' WHERE id = ?", (schedule.id,))
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert calls[0]["cause"] == f"script_refused:{schedule.id}"
    assert calls[0]["package_wide"] is True


def test_owner_gone_at_claim(setup_run):
    db, _, schedule, run_id, calls = setup_run
    db.execute("UPDATE threads SET lifecycle_state = 'purged' WHERE id = 'owner'")
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert calls == [dict(node_id="node", attempt_id="attempt", run_id=run_id, verdict=None,
                          findings=None, version=None, cause=f"script_refused:{schedule.id}", package_wide=True)]


@pytest.mark.asyncio
async def test_shutdown_leaves_run_for_recovery(setup_run, monkeypatch):
    db, _, schedule, run_id, calls = setup_run
    async def run(*args, **kwargs):
        return ScriptRun(0, b"", b"", False, stopped_by_shutdown=True)
    monkeypatch.setattr(script_runner, "run_script", run)
    claimed = step_script_runs.claim(NOW, 1, set(), db)
    await script_runner.run_claimed(schedule, NOW, db=db, step_run=claimed[0][1])
    assert not calls
    assert db.execute("SELECT state FROM step_script_runs").fetchone()[0] == "running"
    step_script_runs.claim(NOW, 0, set(), db)
    assert calls[0]["run_id"] == run_id
    assert calls[0]["cause"] == "stopped"


def test_only_one_run_per_script(setup_run):
    db, _, schedule, run_id, _ = setup_run
    db.execute("INSERT INTO step_script_runs "
               "(run_id,script_id,thread_id,scope_id,node_id,attempt_id,stdin,state,created_at) "
               "VALUES ('second',?,'owner','__workspace__','n','a',X'00','queued',?)", (schedule.id, NOW))
    claims = step_script_runs.claim(NOW, 2, set(), db)
    assert len(claims) == 1
    states = dict(db.execute("SELECT run_id,state FROM step_script_runs").fetchall())
    assert sorted(states.values()) == ["queued", "running"]


def test_name_moves_and_other_caller_refused(setup_run, monkeypatch):
    db, path, old, _, _ = setup_run
    create = store.create_script
    def using_db(*args, **kwargs):
        kwargs["db"] = db
        return create(*args, **kwargs)
    monkeypatch.setattr(store, "create_script", using_db)
    monkeypatch.setattr(store, "pin_script", lambda path, workspace: (path, "hash"))
    params = {"script_path": str(path), "settle_name": "review"}
    with pytest.raises(ValueError, match="Ask the scope coordinator"):
        automations._script_schedule("other", "__workspace__", params)
    result = automations._script_schedule("owner", "__workspace__", params)
    old_payload = db.execute("SELECT payload_json FROM automation_schedules WHERE id=?", (old.id,)).fetchone()[0]
    assert "settle_name" not in old_payload
    assert result["schedule"]["payload"]["settle_name"] == "review"


@pytest.mark.asyncio
async def test_settle_name_scope_reaches_the_conductor_as_its_own_name(monkeypatch):
    # The defect lives in the tool's pre-check, before _script_schedule: a project-less agent
    # must ask the conductor with the name it knows, not with automation's stored token.
    from automation.public import coordinator_scope
    from automation import script_access

    asked = []
    def recording(scope, db=None):
        asked.append(scope)
        return "the-scope-coordinator"   # not the caller, so the pre-check refuses before any review
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", recording)
    monkeypatch.setattr(automations, "_require_context",
                        lambda kwargs: ("owner", {"project_id": None, "user_id": "user"}))
    reviewed = []
    async def no_review(thread_id, params):
        reviewed.append(thread_id)
        raise AssertionError("no review may run")
    monkeypatch.setattr(script_access, "review_script", no_review)

    result = await automations._execute(
        {"_thread_id": "owner", "kind": "script", "authenticated": True, "settle_name": "review"},
        operation="schedule",
    )
    assert asked == [coordinator_scope("__workspace__")]
    assert asked[0] != "__workspace__"
    assert not reviewed
    assert result == "Error: Ask the scope coordinator to register the script with this settle name."


@pytest.mark.asyncio
async def test_approval_notice_row_is_read_before_the_schedule_commit(monkeypatch):
    # The approved notice is sent with a row read before the schedule commits, so nothing
    # suspends between that commit and the notice's admission submit: a tool call stopped
    # there cannot leave an approved schedule whose agent was never told.
    from automation import script_access

    order = []
    row = {"id": "owner"}
    monkeypatch.setattr(automations, "_require_context",
                        lambda kwargs: ("owner", {"project_id": None, "user_id": "user"}))
    async def approve(thread_id, params):
        return None, "hash", {"state": "approved"}
    monkeypatch.setattr(script_access, "review_script", approve)
    def read(thread_id, db=None):
        order.append("read")
        return row
    monkeypatch.setattr("infra.queries.get_thread", read)
    def commit(thread_id, actor_row, operation, params, reviewed):
        order.append("commit")
        return {"schedule": {"id": "schedule-1"}}
    monkeypatch.setattr(automations, "_operate", commit)
    monkeypatch.setattr("infra.state.broadcast_to_user", lambda *args, **kwargs: None)
    sent = []
    async def deliver(thread_id, *args, thread_row=None, **kwargs):
        order.append("send")
        sent.append((thread_id, thread_row))
        return True
    monkeypatch.setattr("events.delivery.deliver_to_thread", deliver)

    await automations._execute(
        {"_thread_id": "owner", "kind": "script", "authenticated": True}, operation="schedule",
    )
    assert order == ["read", "commit", "send"]
    assert sent == [("owner", row)]


def test_settle_name_follows_the_workflows_rule_only(setup_run, monkeypatch):
    # One rule for a settle name on both sides: the workflow validator's text_value, not a
    # second character-and-length rule that refuses a name a workflow may legally use.
    db, path, _, _, _ = setup_run
    create = store.create_script
    def using_db(*args, **kwargs):
        kwargs["db"] = db
        return create(*args, **kwargs)
    monkeypatch.setattr(store, "create_script", using_db)
    monkeypatch.setattr(store, "pin_script", lambda path, workspace: (path, "hash"))
    name = "Legal Review: stage 2"
    result = automations._script_schedule(
        "owner", "__workspace__", {"script_path": str(path), "settle_name": "  " + name + "  "}
    )
    assert result["schedule"]["payload"]["settle_name"] == name
    row = public.settle_script_row(db, settle_name=name, project_id=None)
    assert row is not None and row["id"] == result["schedule"]["id"]
    with pytest.raises(ValueError, match="settle_name must be a non-empty string"):
        automations._script_schedule(
            "owner", "__workspace__", {"script_path": str(path), "settle_name": "   "}
        )


def test_a_re_registration_waiting_for_the_person_takes_the_name_only_when_approved(setup_run, monkeypatch):
    # The schedule already answering for a settle name keeps it while a new one waits for
    # the person, and keeps it for good if they decline; approval moves it.
    from automation import script_decisions
    from automation.script_rule_binding import bindings_for, rules_hash
    from infra.database import write_transaction

    db, path, first, _, _ = setup_run
    monkeypatch.setattr(
        script_decisions, "write_transaction", lambda _db, scope: write_transaction(db, scope=scope),
    )
    pending = {"state": "pending", "application_hash": "a" * 64}

    def register():
        return store.create_script("owner", "__workspace__", script_path=path,
            script_sha256=store.file_sha256(path), cadence_seconds=None, series=[], timeout_seconds=5,
            now=NOW, db=db, settle_name="review", authentication=dict(pending))

    def answering():
        return public.settle_script_row(db, settle_name="review", project_id=None)["id"]

    declined = register()
    assert declined.state == "paused" and answering() == first.id
    script_decisions.decide(declined.id, "user", "a" * 64, False, "")
    assert answering() == first.id

    approved = register()
    assert answering() == first.id
    loaded = rules_hash(bindings_for([approved.id], db)[approved.id])
    script_decisions.decide(approved.id, "user", "a" * 64, True, loaded)
    assert answering() == approved.id
