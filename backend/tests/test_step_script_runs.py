"""The step script queue runs and settles through the real database path."""

import json
import sqlite3

import pytest

import plans.public
from automation import public, script_readings, script_runner, step_script_runs
from automation import script_schedules as store
from automation.script_sandbox import ScriptRun, ScriptSandboxError
from infra.database import write_transaction
from infra.schema import SCHEMA_SQL

NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture
def setup_run(tmp_path, monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('owner','user','t','t')")
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: "owner")
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: "owner")
    monkeypatch.setattr(public, "_wake_sweep", lambda items: None)
    calls = []
    monkeypatch.setattr(plans.public, "settle_step_from_script", lambda conn, **kw: calls.append(kw), raising=False)
    monkeypatch.setattr(plans.public, "thread_paused_since", lambda conn, sid: None)
    monkeypatch.setattr(script_runner.REGISTRY, "ensure_loaded", lambda db: None)
    script_runner._in_flight.clear()
    script_runner._holds.clear()
    path = tmp_path / "run.py"
    path.write_text("pass")
    schedule = store.create_script("owner", "__workspace__", script_path=path,
        script_sha256=store.file_sha256(path), cadence_seconds=None, series=[], timeout_seconds=5,
        now=NOW, db=db, settle_name="review")
    with write_transaction(db, scope="test") as conn:
        run_id = public.start_step_script(conn, settle_name="review", project_id=None,
                                          node_id="node", attempt_id="attempt", stdin=b"input")
    yield db, path, schedule, run_id, calls
    db.close()


def line(result="pass", findings="the totals are right", version="v1"):
    return json.dumps({"verdict": {"result": result, "findings": findings, "version": version}})


@pytest.mark.asyncio
@pytest.mark.parametrize("stdout,code,timeout,expected", [
    (line(), 0, False, ("pass", "the totals are right", "v1", None, False)),
    (line("fail", "problem"), 0, False, ("fail", "problem", "v1", None, False)),
    (line("pass", ""), 0, False, (None, None, None, "findings_empty", False)),  # a verdict that says nothing
    (line("pass", "") + "\n" + line(), 0, False, (None, None, None, "no_verdict", False)),  # two lines: which one?
    ("", 0, False, (None, None, None, "no_verdict", False)),
    (line() + "\n" + line(), 0, False, (None, None, None, "no_verdict", False)),
    ('{"verdict": {"result": "pass"}}', 0, False, (None, None, None, "no_verdict", False)),
    (line(), 1, False, (None, None, None, "crashed", False)),
    ("", 0, True, (None, None, None, "timed_out", False)),
])
async def test_run_terminal_results(setup_run, monkeypatch, stdout, code, timeout, expected):
    db, path, schedule, run_id, calls = setup_run
    async def run(*args, **kwargs):
        assert kwargs["run_id"] == run_id
        assert kwargs["stdin"] == b"input"
        assert "trace" not in kwargs and "rule_id" not in kwargs
        return ScriptRun(code, stdout.encode(), b"", timeout)
    monkeypatch.setattr(script_runner, "run_script", run)
    async def db_call(owned, fn, *args, **kwargs):
        return fn(*args, **kwargs)
    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", db_call)
    async def admit(schedule, report, *args, **kwargs):
        return report
    monkeypatch.setattr(script_runner.script_event_lines, "admit_events", admit)
    claims = step_script_runs.claim(NOW, 1, set(), db)
    assert db.execute("SELECT stdin FROM step_script_runs").fetchone()[0] is None
    assert len(claims) == 1
    await script_runner.run_claimed(*claims[0][:1], NOW, db=db, step_run=claims[0][1])
    assert len(calls) == 1
    assert db.execute("SELECT COUNT(*) FROM messages WHERE role='system'").fetchone()[0] == 0
    assert (calls[0]["verdict"], calls[0]["findings"], calls[0]["version"], calls[0]["cause"], calls[0]["package_wide"]) == expected
    with write_transaction(db, scope="test") as conn:
        assert not step_script_runs.end(conn, run_id, cause="stopped")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_sweep_drives_step_run(setup_run, monkeypatch):
    db, _, _, run_id, calls = setup_run
    async def run(*args, **kwargs):
        return ScriptRun(0, line().encode(), b"", False)
    async def db_call(owned, fn, *args, **kwargs):
        return fn(*args[:-1], db, **kwargs) if owned is None else fn(*args, **kwargs)
    async def admit(schedule, report, *args, **kwargs):
        return report
    monkeypatch.setattr(script_runner, "run_script", run)
    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", db_call)
    monkeypatch.setattr(script_runner.script_event_lines, "admit_events", admit)
    assert await script_runner.drive(NOW, db=db) == 1
    for task in list(script_runner._in_flight.values()):
        await task
    assert calls[0]["run_id"] == run_id
    assert calls[0]["verdict"] == "pass"


def test_missing_name_and_stale_coordinator(setup_run, monkeypatch):
    db, _, _, _, _ = setup_run
    with write_transaction(db, scope="test") as conn:
        with pytest.raises(public.StepScriptUnavailable, match="settle_script_missing:missing"):
            public.start_step_script(conn, settle_name="missing", project_id=None, node_id="n", attempt_id="a", stdin=b"")
        monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: "another")
        with pytest.raises(public.StepScriptUnavailable, match="settle_script_missing:review"):
            public.start_step_script(conn, settle_name="review", project_id=None, node_id="n", attempt_id="a", stdin=b"")


def test_lost_and_paused(setup_run, monkeypatch):
    db, _, _, run_id, calls = setup_run
    monkeypatch.setattr(plans.public, "thread_paused_since", lambda conn, sid: NOW)
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert db.execute("SELECT state FROM step_script_runs").fetchone()[0] == "queued"
    monkeypatch.setattr(plans.public, "thread_paused_since", lambda conn, sid: None)
    assert step_script_runs.claim(NOW, 1, set(), db)
    assert not step_script_runs.claim(NOW, 0, set(), db)
    assert calls[0]["cause"] == "stopped"
    assert calls[0]["run_id"] == run_id


# A made-up credential-shaped value, so the test can see the sanitizer took it out.
FAKE_VALUE = "abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.mark.parametrize("stderr,expected", [
    (b"", "crashed"),
    (b"Traceback (most recent call last):\n  File \"settle.py\", line 9\n"
     b"review-gate settle: the head is not ready for review yet\n\n",
     "crashed: review-gate settle: the head is not ready for review yet"),
])
def test_a_crash_tells_the_author_the_scripts_last_error_line(setup_run, stderr, expected):
    _, _, schedule, run_id, _ = setup_run
    run = ScriptRun(1, b"", stderr, False)
    report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
    assert report.step_cause == expected


def test_a_credential_in_the_crash_line_is_redacted(setup_run):
    _, _, schedule, run_id, _ = setup_run
    header = "Author" + "ization: " + "Bearer "
    run = ScriptRun(1, b"", ("refused: " + header + FAKE_VALUE).encode(), False)
    cause = script_readings.build_report(schedule, run, run_id=run_id, step_run=True).step_cause
    assert cause.startswith("crashed: refused:")
    assert FAKE_VALUE[:12] not in cause


def test_a_key_cut_short_by_the_stream_cap_is_redacted_whole(setup_run):
    # The sandbox keeps only the start of stderr, so a key printed near the cap ends mid-body;
    # its last body line, read alone, is not credential-shaped.
    _, _, schedule, run_id, _ = setup_run
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    stderr = "\n".join(["dumping config", begin, FAKE_VALUE * 2, FAKE_VALUE.upper() * 2])
    run = ScriptRun(1, b"", stderr.encode(), False)
    cause = script_readings.build_report(schedule, run, run_id=run_id, step_run=True).step_cause
    assert cause.startswith("crashed")
    assert FAKE_VALUE[:12] not in cause and FAKE_VALUE.upper()[:12] not in cause


def test_a_key_body_that_starts_before_the_tail_is_redacted(setup_run):
    # The key's BEGIN line is more than the stored error keeps away from the end, so the tail
    # starts inside the body: the body must still be redacted, because the sanitizer saw it whole.
    _, _, schedule, run_id, _ = setup_run
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    body = "\n".join(FAKE_VALUE.upper() + str(i) * 30 for i in range(10))
    stderr = "starting\n" + begin + "\n" + body
    run = ScriptRun(1, b"", stderr.encode(), False)
    report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
    assert FAKE_VALUE.upper()[:12] not in report.error
    assert FAKE_VALUE.upper()[:12] not in report.signals[0].summary
    assert FAKE_VALUE.upper()[:12] not in report.step_cause


@pytest.mark.parametrize("line", [
    "Author" + "ization: " + "Bearer " + FAKE_VALUE,
    "api" + "_key=" + FAKE_VALUE,
])
def test_a_one_line_credential_the_tail_starts_inside_is_redacted(setup_run, line):
    # These are recognized by the text in front of the value. The tail is cut after the
    # sanitizer ran, so no cut separates a value from that text; the sweep puts the tail's
    # start at every character of the line.
    _, _, schedule, run_id, _ = setup_run
    tail = script_readings.ERROR_TAIL_CHARS
    for pad in range(tail - len(line) - 2, tail):
        run = ScriptRun(1, b"", ("starting\n" + line + "\n" + "z" * pad).encode(), False)
        report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
        assert FAKE_VALUE[-12:] not in report.error, pad
        assert FAKE_VALUE[-12:] not in report.signals[0].summary, pad


def test_a_long_error_keeps_the_end_of_stderr_and_fits_the_stored_error(setup_run):
    _, _, schedule, run_id, _ = setup_run
    stderr = ("x" * 2000 + "\nlast line of the script").encode()
    run = ScriptRun(1, b"", stderr, False)
    report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
    prefix = "exited with code 1: "
    assert len(report.error) == len(prefix) + script_readings.ERROR_TAIL_CHARS <= store.MAX_ERROR_CHARS
    assert report.error.startswith(prefix)
    assert report.error.endswith("last line of the script")


def test_a_short_error_is_kept_whole(setup_run):
    _, _, schedule, run_id, _ = setup_run
    run = ScriptRun(1, b"", b"boom: no such file\n", False)
    report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
    assert report.error == "exited with code 1: boom: no such file"


def test_no_error_output_is_said_plainly(setup_run):
    _, _, schedule, run_id, _ = setup_run
    run = ScriptRun(1, b"", b"", False)
    report = script_readings.build_report(schedule, run, run_id=run_id, step_run=True)
    assert report.error == "exited with code 1: no error output"
    assert report.step_cause == "crashed"


@pytest.mark.asyncio
async def test_a_failed_run_stores_no_key_body(setup_run, monkeypatch):
    # Through the runner: what is stored on the schedule and what the step's author is told.
    db, _, schedule, _, calls = setup_run
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    body = "\n".join(FAKE_VALUE.upper() + str(i) * 30 for i in range(10))
    async def run(*args, **kwargs):
        return ScriptRun(1, b"", ("starting\n" + begin + "\n" + body).encode(), False)
    async def db_call(owned, fn, *args, **kwargs):
        return fn(*args, **kwargs)
    async def admit(schedule, report, *args, **kwargs):
        return report
    monkeypatch.setattr(script_runner, "run_script", run)
    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", db_call)
    monkeypatch.setattr(script_runner.script_event_lines, "admit_events", admit)
    claims = step_script_runs.claim(NOW, 1, set(), db)
    await script_runner.run_claimed(*claims[0][:1], NOW, db=db, step_run=claims[0][1])
    stored = db.execute(
        "SELECT last_status, last_error FROM automation_schedules WHERE id=?", (schedule.id,),
    ).fetchone()
    assert stored["last_status"] == "error"
    assert stored["last_error"].startswith("exited with code 1: ")
    assert FAKE_VALUE.upper()[:12] not in stored["last_error"]
    assert FAKE_VALUE.upper()[:12] not in calls[0]["cause"]
