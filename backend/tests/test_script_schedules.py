"""Model-free script schedules: registration, the runner phase, emission."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from automation import schedules, script_runner
from automation import script_schedules as store
from automation.script_readings import build_report, classify
from automation.script_sandbox import STDOUT_CAP_BYTES, ScriptRun, script_command
from infra.schema import SCHEMA_SQL

T0 = "2026-01-01T12:00:00+00:00"
HOUR = 3600
_runner_db: sqlite3.Connection | None = None
_finished_at = T0


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA_SQL)
    db.execute(
        "INSERT INTO threads (id,user_id,created_at,updated_at) "
        "VALUES ('owner','user','t','t')"
    )
    db.commit()
    return db


def _script(tmp_path: Path, body: str = "print('x')") -> Path:
    path = tmp_path / "watch.py"
    path.write_text(body)
    return path


def _register(db, tmp_path, *, series=None, cadence=600, now=T0, thread="owner", timeout=30):
    path = _script(tmp_path)
    return store.create_script(
        thread,
        "__workspace__",
        script_path=path,
        script_sha256=store.file_sha256(path),
        cadence_seconds=cadence,
        series=series
        or [store.Series("cost", "usd", 0.0, 10.0)],
        timeout_seconds=timeout,
        now=now,
        db=db,
    )


def _run(stdout: str = "", *, code: int = 0, timed_out: bool = False, stderr: str = ""):
    return ScriptRun(code, stdout.encode(), stderr.encode(), timed_out)


@pytest.fixture(autouse=True)
def _reset_runner(monkeypatch):
    global _finished_at, _runner_db
    script_runner._in_flight.clear()
    _runner_db = None
    _finished_at = T0
    monkeypatch.setattr(script_runner, "finished_at", lambda: _finished_at)
    monkeypatch.setattr(
        script_runner, "_drive_owner", _no_drive, raising=True,
    )

    async def run_with_test_db(owned_db, fn, *args, **kwargs):
        if owned_db is not None:
            return fn(*args, **kwargs)
        assert _runner_db is not None
        return fn(*args[:-1], _runner_db, **kwargs)

    monkeypatch.setattr(script_runner, "run_in_db_unless_owned", run_with_test_db)


async def _no_drive(_thread_id: str) -> None:
    return None


def _use_run(monkeypatch, run: ScriptRun):
    calls: list[str] = []

    async def fake(thread_id, project_id, path, *, run_id, timeout_seconds):
        calls.append(thread_id)
        return run

    monkeypatch.setattr(script_runner, "run_script", fake)
    return calls


async def _settle_all(db, now):
    global _finished_at, _runner_db
    _runner_db = db
    _finished_at = now
    started = await script_runner.drive(now, db=db)
    for task in list(script_runner._in_flight.values()):
        await task
    return started


def _wakes(db):
    return db.execute(
        "SELECT content FROM messages WHERE role='system' "
        "AND content LIKE '[EVENT: script.%' ORDER BY rowid"
    ).fetchall()


# --- registration ---------------------------------------------------------


def test_registration_bounds_and_series_validation(tmp_path):
    db = _db()
    with pytest.raises(ValueError, match="cadence_seconds must be at least"):
        _register(db, tmp_path, cadence=store.MIN_CADENCE_SECONDS - 1)
    with pytest.raises(ValueError, match="calendar"):
        _register(db, tmp_path, cadence=10**12)
    with pytest.raises(ValueError, match="min must not exceed max"):
        store.parse_series([{"key": "a", "min": 5, "max": 1}])
    with pytest.raises(ValueError, match="unique"):
        store.parse_series([{"key": "a"}, {"key": "a"}])
    with pytest.raises(ValueError, match="key"):
        store.parse_series([{"key": "Bad Key"}])
    with pytest.raises(ValueError, match="number"):
        store.parse_series([{"key": "a", "max": "9"}])
    with pytest.raises(ValueError, match="finite"):
        store.parse_series([{"key": "a", "max": float("inf")}])
    with pytest.raises(ValueError, match="worse"):
        store.parse_series([{"key": "a", "worse": "sideways"}])
    with pytest.raises(ValueError, match="reduce"):
        store.parse_series([{"key": "a", "reduce": "median"}])
    kept = store.parse_series([{"key": "a", "worse": "up", "reduce": "mean"}])[0]
    assert (kept.worse, kept.reduce) == ("up", "mean")
    assert store.parse_series([{"key": "b"}])[0].reduce == "last"


def test_script_has_no_expiry_and_per_agent_cap(tmp_path):
    db = _db()
    schedule = _register(db, tmp_path)
    assert schedule.kind == "script"
    assert schedule.max_runs == store.UNBOUNDED_RUNS
    for _ in range(store.MAX_PER_AGENT - 1):
        _register(db, tmp_path)
    with pytest.raises(ValueError):
        _register(db, tmp_path)


def test_pin_script_records_sha_and_rejects_out_of_scope(tmp_path, monkeypatch):
    path = _script(tmp_path, "print(1)")
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *_a, **_k: True)
    resolved, digest = store.pin_script(str(path), workspace=tmp_path)
    assert resolved == path.resolve()
    assert digest == store.file_sha256(path)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *_a, **_k: False)
    with pytest.raises(ValueError, match="outside"):
        store.pin_script(str(path), workspace=tmp_path)


def test_script_schedule_is_never_a_continuation_wake(tmp_path):
    db = _db()
    _register(db, tmp_path)
    assert schedules.due("2027-01-01T00:00:00+00:00", db=db) == []
    assert [s.kind for s in store.due_scripts("2027-01-01T00:00:00+00:00", db=db)] == [
        "script"
    ]


# --- claim ----------------------------------------------------------------


def test_claim_is_exactly_once_and_skips_missed_slots(tmp_path):
    db = _db()
    schedule = _register(db, tmp_path, cadence=600)
    later = "2026-01-01T15:00:00+00:00"  # many missed slots
    assert store.claim(schedule, later, db=db) is True
    assert store.claim(schedule, later, db=db) is False
    row = schedules.get(schedule.id, db=db)
    assert row.running_since == later
    assert row.next_run_at > later


# --- runner emission ------------------------------------------------------


@pytest.mark.asyncio
async def test_in_bounds_reading_is_a_passive_note_not_a_wake(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    _use_run(monkeypatch, _run('{"series":"cost","value":3.5}\n'))
    assert await _settle_all(db, T0) == 1
    row = schedules.get(schedule.id, db=db)
    assert (row.last_status, row.runs, row.running_since) == ("ok", 1, None)
    assert row.noted_at == T0
    assert _wakes(db) == []
    notes = db.execute(
        "SELECT summary FROM context_change_journal "
        "WHERE object_kind='thread_context'"
    ).fetchall()
    assert len(notes) == 1 and "cost = 3.5 usd" in notes[0][0]


@pytest.mark.asyncio
async def test_run_without_settled_measures_keeps_the_prior_measure_summary(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    db.execute("UPDATE automation_schedules SET last_measures='measures: 2 recorded, 0 refused (measure_status)'")
    _use_run(monkeypatch, _run())

    await _settle_all(db, T0)

    assert schedules.get(schedule.id, db=db).last_measures == "measures: 2 recorded, 0 refused (measure_status)"


@pytest.mark.asyncio
async def test_run_whose_measure_lines_were_all_refused_replaces_the_prior_summary(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    db.execute("UPDATE automation_schedules SET last_measures='measures: 2 recorded, 0 refused (measure_status)'")
    _use_run(monkeypatch, _run(json.dumps({"measure": {"attributes": {}}}) + "\n"))  # malformed: refused

    await _settle_all(db, T0)

    assert schedules.get(schedule.id, db=db).last_measures == "measures: 0 recorded, 1 refused (measure_status)"


@pytest.mark.asyncio
async def test_unbounded_series_never_wakes_or_notes(tmp_path, monkeypatch):
    db = _db()
    _register(db, tmp_path, series=[store.Series("calls", "")])
    _use_run(monkeypatch, _run('{"series":"calls","value":1e9}\n'))
    await _settle_all(db, T0)
    assert _wakes(db) == []
    assert db.execute(
        "SELECT COUNT(*) FROM context_change_journal WHERE object_kind='thread_context'"
    ).fetchone()[0] == 0


def test_rejected_script_wake_is_parked(tmp_path, monkeypatch):
    from automation import script_readings

    db = _db()
    schedule = _register(db, tmp_path)

    def reject(*_args, **_kwargs):
        raise ValueError("event wake target is unavailable")

    monkeypatch.setattr("events.delivery.enqueue_event_wake", reject)
    assert script_readings._wake(
        db, schedule, script_readings.Signal("breach", "cost", "over budget"), T0,
    ) is False
    parked = db.execute(
        "SELECT internal_event,reason,external_id FROM dead_letter_events"
    ).fetchone()
    assert tuple(parked) == ("script.breach", "owner_inactive", schedule.id)


@pytest.mark.asyncio
async def test_non_finite_reading_is_an_error_not_a_reading(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    _use_run(monkeypatch, _run('{"series":"cost","value":NaN}\n'))
    await _settle_all(db, T0)
    assert schedules.get(schedule.id, db=db).last_status == "error"


@pytest.mark.asyncio
async def test_notes_are_rate_limited_to_one_per_hour(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path, cadence=300)
    _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    await _settle_all(db, T0)
    await _settle_all(db, "2026-01-01T12:05:00+00:00")
    await _settle_all(db, "2026-01-01T13:00:00+00:00")
    count = db.execute(
        "SELECT COUNT(*) FROM context_change_journal WHERE object_kind='thread_context'"
    ).fetchone()[0]
    assert count == 2
    assert schedules.get(schedule.id, db=db).runs == 3


@pytest.mark.asyncio
async def test_breach_wakes_once_per_series_per_day(tmp_path, monkeypatch):
    db = _db()
    _register(db, tmp_path, cadence=300)
    _use_run(monkeypatch, _run('{"series":"cost","value":99}\n'))
    await _settle_all(db, T0)
    await _settle_all(db, "2026-01-01T12:05:00+00:00")
    wakes = _wakes(db)
    assert len(wakes) == 1
    assert "above its max" in wakes[0][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run", "status"),
    [
        (_run(timed_out=True), "timeout"),
        (_run(code=3, stderr="boom"), "error"),
        (_run("not json\n"), "error"),
        (_run(""), "no_data"),
    ],
)
async def test_failure_states_wake_and_record_status(tmp_path, monkeypatch, run, status):
    db = _db()
    schedule = _register(db, tmp_path)
    _use_run(monkeypatch, run)
    await _settle_all(db, T0)
    row = schedules.get(schedule.id, db=db)
    assert row.last_status == status
    assert row.state == "active"
    assert len(_wakes(db)) >= 1


@pytest.mark.asyncio
async def test_changed_script_file_stops_runs_and_wakes_owner(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    calls = _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    Path(schedule.script_path).write_text("print('tampered')")
    await _settle_all(db, T0)
    row = schedules.get(schedule.id, db=db)
    assert calls == []  # never executed
    assert (row.state, row.last_status) == ("paused", "hash_mismatch")
    assert len(_wakes(db)) == 1
    assert await _settle_all(db, "2026-01-02T00:00:00+00:00") == 0


@pytest.mark.asyncio
async def test_changed_approved_script_never_executes(tmp_path, monkeypatch):
    from dataclasses import replace

    db = _db()
    schedule = replace(_register(db, tmp_path), payload={"authentication": {"state": "approved"}})
    calls = _use_run(monkeypatch, _run())
    Path(schedule.script_path).write_text("print('changed')")
    report = await script_runner._execute(schedule)
    assert report.status == "hash_mismatch"
    assert calls == []


def _approved(db, tmp_path, *, tree_sha256: str | None = None):
    from dataclasses import replace

    auth = {"state": "approved", **({"tree_sha256": tree_sha256} if tree_sha256 else {})}
    schedule = _register(db, tmp_path)
    return replace(schedule, payload={**(schedule.payload or {}), "authentication": auth})


def _use_authenticated_run(monkeypatch) -> list[Path]:
    calls: list[Path] = []

    async def fake(thread_id, project_id, path, *, run_id, timeout_seconds, authenticated=False, saved_items=None):
        assert authenticated
        calls.append(path)
        return _run('{"series":"cost","value":1}\n')

    monkeypatch.setattr(script_runner, "run_script", fake)
    return calls


@pytest.mark.asyncio
async def test_approved_script_stops_when_a_file_in_its_folder_changes(tmp_path, monkeypatch):
    from automation import script_tree

    (tmp_path / "helper.py").write_text("VALUE = 1\n")
    db = _db()
    entry = _script(tmp_path)
    schedule = _approved(db, tmp_path, tree_sha256=script_tree.tree_sha256(script_tree.read_tree(entry)))
    calls = _use_authenticated_run(monkeypatch)
    assert (await script_runner._execute(schedule)).status == "ok"
    (tmp_path / "helper.py").write_text("VALUE = 2\n")
    report = await script_runner._execute(schedule)
    assert report.status == "hash_mismatch"
    assert "keep what it writes elsewhere" in (report.error or "")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_approval_without_a_folder_hash_never_runs(tmp_path, monkeypatch):
    db = _db()
    schedule = _approved(db, tmp_path)
    calls = _use_authenticated_run(monkeypatch)
    report = await script_runner._execute(schedule)
    assert report.status == "hash_mismatch"
    assert "its approval covers only the script file, not the other files in its folder" in (report.error or "")
    assert "changed, appeared or went away" not in (report.error or "")
    assert "schedule it again with authenticated=true" in (report.error or "")
    assert calls == []


@pytest.mark.asyncio
async def test_approved_script_keeps_running_when_finder_adds_its_metadata(tmp_path, monkeypatch):
    from automation import script_tree

    db = _db()
    entry = _script(tmp_path)
    schedule = _approved(db, tmp_path, tree_sha256=script_tree.tree_sha256(script_tree.read_tree(entry)))
    calls = _use_authenticated_run(monkeypatch)
    (tmp_path / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    assert (await script_runner._execute(schedule)).status == "ok"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_an_unreadable_folder_names_the_file_and_its_fix(tmp_path, monkeypatch):
    from automation import script_tree

    db = _db()
    entry = _script(tmp_path)
    schedule = _approved(db, tmp_path, tree_sha256=script_tree.tree_sha256(script_tree.read_tree(entry)))
    calls = _use_authenticated_run(monkeypatch)
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "helper.py").write_text("X = 1\n")
    (tmp_path / "lib" / "helper.py").chmod(0)
    report = await script_runner._execute(schedule)
    assert report.status == "hash_mismatch"
    assert "lib/helper.py in the script's folder can't be read; make it readable" in (report.error or "")
    assert "Errno" not in (report.error or "")
    assert calls == []


@pytest.mark.asyncio
async def test_a_folder_the_tree_refuses_names_its_own_fix(tmp_path, monkeypatch):
    from automation import script_tree

    db = _db()
    entry = _script(tmp_path)
    schedule = _approved(db, tmp_path, tree_sha256=script_tree.tree_sha256(script_tree.read_tree(entry)))
    calls = _use_authenticated_run(monkeypatch)
    outside = tmp_path.parent / f"{tmp_path.name}-outside.py"
    outside.write_text("X = 1\n")
    (tmp_path / "linked.py").symlink_to(outside)
    report = await script_runner._execute(schedule)
    assert report.status == "hash_mismatch"
    assert "linked.py in the script's folder is a link" in (report.error or "")
    assert calls == []


@pytest.mark.asyncio
async def test_restart_marks_in_flight_run_interrupted_without_replay(
    tmp_path, monkeypatch,
):
    db = _db()
    schedule = _register(db, tmp_path)
    assert store.claim(schedule, T0, db=db)  # a prior process claimed it, then died
    calls = _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    await _settle_all(db, "2026-01-01T12:00:30+00:00")
    row = schedules.get(schedule.id, db=db)
    assert row.last_status == "interrupted"
    assert row.running_since is None
    assert calls == []
    assert _wakes(db) == []


@pytest.mark.asyncio
async def test_concurrency_cap_limits_started_runs(tmp_path, monkeypatch):
    db = _db()
    for _ in range(4):
        _register(db, tmp_path)
    _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    assert await _settle_all(db, T0) == script_runner.SCRIPT_RUN_CAP
    assert await _settle_all(db, T0) == script_runner.SCRIPT_RUN_CAP


@pytest.mark.asyncio
async def test_concurrency_cap_reclaims_completed_task_before_claiming(tmp_path, monkeypatch):
    db = _db()
    for _ in range(script_runner.SCRIPT_RUN_CAP):
        _register(db, tmp_path)
    completed = asyncio.create_task(asyncio.sleep(0))
    await completed
    script_runner._in_flight["completed"] = completed
    _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))

    assert await _settle_all(db, T0) == script_runner.SCRIPT_RUN_CAP


@pytest.mark.asyncio
async def test_detached_script_runs_open_their_own_database_connection(tmp_path, monkeypatch):
    db = _db()
    _register(db, tmp_path)
    seen = []

    async def record_run(_schedule, _started_at, *, db=None):
        seen.append(db)

    monkeypatch.setattr(script_runner, "run_claimed", record_run)
    assert await script_runner.drive(T0, db=db) == 1
    await asyncio.gather(*script_runner._in_flight.values())
    assert seen == [None]


@pytest.mark.asyncio
async def test_unavailable_owner_cancels_schedule_without_running(
    tmp_path, monkeypatch,
):
    db = _db()
    schedule = _register(db, tmp_path)
    db.execute(
        "UPDATE threads SET lifecycle_state='purged' WHERE id='owner'"
    )
    calls = _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    assert await _settle_all(db, T0) == 0
    row = schedules.get(schedule.id, db=db)
    assert (row.state, row.last_status) == ("cancelled", "owner_gone")
    assert calls == []


def test_deleting_owner_cancels_its_script_schedules(tmp_path):
    db = _db()
    schedule = _register(db, tmp_path)
    assert schedules.retire_for_thread("owner", T0, db=db) == 1
    assert schedules.get(schedule.id, db=db).state == "cancelled"


# --- pure report + sandbox command ---------------------------------------


def test_classify_uses_only_registered_bounds():
    series = store.Series("x", "", 1.0, 2.0)
    assert [classify(series, v) for v in (0.5, 1.5, 3)] == ["low", "ok", "high"]
    assert classify(store.Series("y", ""), 1e9) == "ok"


def test_oversized_output_is_an_error_not_a_reading(tmp_path):
    db = _db()
    schedule = _register(db, tmp_path)
    big = _run('{"series":"cost","value":1}\n' * 5000)
    assert big.over_cap
    report = build_report(schedule, big, run_id="run-1")
    assert report.status == "error" and report.readings == []


def test_script_command_caps_stdout_and_keeps_exit_code(tmp_path):
    path = tmp_path / "flood.sh"
    path.write_text("#!/bin/bash\nyes | head -c 10000000\nexit 7\n")
    path.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", script_command(path)], capture_output=True, timeout=30,
    )
    assert len(result.stdout) == STDOUT_CAP_BYTES + 1
    assert result.returncode != 0


def test_script_command_reads_its_input_file_on_stdin_and_nothing_without_one(tmp_path):
    path = tmp_path / "echo.sh"
    path.write_text("#!/bin/bash\ncat\n")
    path.chmod(0o755)
    given = tmp_path / "input.json"
    given.write_text('{"type": "qa.route"}')
    read = subprocess.run(["bash", "-c", script_command(path, given)], capture_output=True, timeout=30)
    none = subprocess.run(["bash", "-c", script_command(path)], capture_output=True, timeout=30)
    assert (read.returncode, read.stdout) == (0, b'{"type": "qa.route"}')
    assert (none.returncode, none.stdout) == (0, b"")

def test_deleting_the_owner_removes_its_schedules_and_the_thread(tmp_path):
    from core.thread_family import delete_thread_family

    from infra.database import write_transaction

    db = _db()
    _register(db, tmp_path)
    db.commit()
    with write_transaction(db, scope="test_delete_owner") as conn:
        delete_thread_family(conn, ["owner"])
    assert db.execute("SELECT COUNT(*) FROM automation_schedules").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0


def test_run_settling_after_owner_deletion_is_dropped(tmp_path):
    db = _db()
    schedule = _register(db, tmp_path)
    report = build_report(schedule, _run('{"series":"cost","value":1}\n'), run_id="run-1")
    db.execute("DELETE FROM automation_schedules")
    assert script_runner.settle(schedule, report, T0, db) is False


@pytest.mark.asyncio
async def test_settlement_failure_records_error_and_clears_claim(tmp_path, monkeypatch):
    db = _db()
    _register(db, tmp_path)
    _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))

    def fail_settle(*_args, **_kwargs):
        raise RuntimeError("journal write failed")

    monkeypatch.setattr(script_runner, "settle", fail_settle)
    assert await _settle_all(db, T0) == 1
    row = db.execute(
        "SELECT running_since,last_status,last_error FROM automation_schedules"
    ).fetchone()
    assert row["running_since"] is None
    assert row["last_status"] == "error"
    assert "journal write failed" in row["last_error"]


@pytest.mark.integration
def test_tool_registers_script_and_lists_its_status(isolated_db, tmp_path, monkeypatch):
    from infra.database import get_db
    from tools import automations

    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,created_at,updated_at) "
            "VALUES ('owner','user','t','t')"
        )
        db.commit()
    finally:
        db.close()
    path = _script(tmp_path)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *_a, **_k: True)
    actor = {"project_id": None}
    created = automations._operate(
        "owner", actor, "schedule",
        {
            "kind": "script", "script_path": str(path), "cadence_seconds": 600,
            "series": [{"key": "cost", "unit": "usd", "max": 5, "worse": "up"}],
        },
    )["schedule"]
    assert created["kind"] == "script" and created["script_sha256"]
    listed = automations._operate("owner", actor, "list", {})["schedules"]
    assert [item["id"] for item in listed] == [created["id"]]
    assert listed[0]["last_status"] is None
    rules_only = automations._operate(
        "owner", actor, "schedule", {"kind": "script", "script_path": str(path)},
    )["schedule"]
    assert (rules_only["state"], rules_only["spec"], rules_only["next_run_at"]) == ("active", "", None)
    assert rules_only["runs_from"].startswith("event rules only")
    shown = {item["id"]: item for item in automations._operate("owner", actor, "list", {})["schedules"]}
    assert shown[rules_only["id"]]["next_run_at"] is None and "runs_from" not in shown[created["id"]]
    assert shown[rules_only["id"]]["runs_from"].startswith("event rules only")
    with pytest.raises(ValueError, match="script_path"):
        automations._operate("owner", actor, "schedule", {"kind": "script"})
    with pytest.raises(ValueError, match="spec"):
        automations._operate("owner", actor, "schedule", {"kind": "cadence"})
    assert automations._operate(
        "owner", actor, "cancel", {"schedule_id": created["id"]},
    ) == {"cancelled": True}


@pytest.mark.asyncio
async def test_run_is_recorded_at_its_finish_time_not_its_start(tmp_path, monkeypatch):
    db = _db()
    schedule = _register(db, tmp_path)
    finish = "2026-01-01T12:04:00+00:00"
    monkeypatch.setattr(script_runner, "finished_at", lambda: finish)
    _use_run(monkeypatch, _run('{"series":"cost","value":1}\n'))
    await _settle_all(db, T0)
    row = schedules.get(schedule.id, db=db)
    assert (row.last_run_at, row.noted_at) == (finish, finish)
    assert row.next_run_at > T0  # the claimed slot still came from the start


def test_the_cadence_floor_is_the_sweep_interval_and_has_no_ceiling(tmp_path):
    """Script runs are claimed by the continuation sweep, so its interval is the shortest
    cadence that can be kept; any longer one, a month included, is accepted."""
    from automation.continuation.loop import CONTINUATION_SWEEP_INTERVAL

    assert store.MIN_CADENCE_SECONDS == CONTINUATION_SWEEP_INTERVAL
    db = _db()
    _register(db, tmp_path, cadence=store.MIN_CADENCE_SECONDS)
    _register(db, tmp_path, cadence=31 * 24 * 60 * 60, thread="owner")


def test_a_timed_out_run_states_its_limit_and_offers_no_reschedule(tmp_path):
    """Event rules start a script by its id, so a timeout report never tells the owner to
    cancel and schedule it again: the new id would be one no rule starts. The ceiling holds."""
    db = _db()
    below = _register(db, tmp_path, timeout=30)
    report = build_report(below, _run(timed_out=True), run_id="r")
    assert report.error.endswith("did not finish within 30 s and was stopped")
    assert "schedule it again" not in report.error
    with pytest.raises(ValueError, match="between 1 and"):
        _register(db, tmp_path, timeout=store.MAX_TIMEOUT_SECONDS + 1)
