"""Durable cleanup days, Update windows, process loss and message-link reconciliation."""

import asyncio
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from zoneinfo import ZoneInfo

import pytest

from core.file_cleanup_state import load_state
from infra.message_link_keep import LINK_VISIBILITY_PATH
from infra.queries import insert_message
from infra.settings import set_setting
from jobs import file_cleanup_day as day, file_cleanup_run as run
from tests.file_cleanup_helpers import (  # noqa: F401
    AGENT, DAY, SECOND, SOON, STARTED, WHEN, agent, db, holding_folders, make_file, removals, workspace,
)


def local(at, clock=time(12), zone=timezone.utc):
    return datetime.combine(at.date(), clock, zone)


def state(db, now):
    row = db.execute("SELECT status,result_json FROM fact_extraction_runs WHERE run_date=?",
                     (day.record_key(now.date()),)).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, {})


def thread(db, thread_id=AGENT):
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user-1','model','t','t')",
               (thread_id,))
    db.commit()


def child(db, workspace, step, **parameters):
    target = db.execute("PRAGMA database_list").fetchone()[2]
    script = Path(__file__).with_name("file_cleanup_process.py")
    return subprocess.Popen(
        [sys.executable, str(script), target, json.dumps({"do": [step], **parameters})],
        env={**os.environ, "CORSIA_WORKSPACE": str(workspace)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def joined(process, code=0):
    stdout, stderr = process.communicate(timeout=60)
    assert process.returncode == code, (stdout, stderr)


def test_seeded_rollout_is_not_activation(db, agent):
    file = make_file(agent / "working" / "due.txt")
    db.execute("DELETE FROM settings WHERE key='file_cleanup'")
    db.commit()
    assert db.execute("SELECT 1 FROM file_cleanup_rollout").fetchone() is not None
    run.run_once(db, local(WHEN))
    assert state(db, WHEN) == (None, {}) and file.exists()


def test_start_minute_sleep_and_new_local_day(db):
    now = local(WHEN)
    start = day.planned_start(now.date(), load_state(db)["activated_at"]).replace(tzinfo=now.tzinfo)
    assert time(4, 10) <= start.time() <= time(5, 9)
    for instant, expected in ((start - SECOND, False), (start, True), (start + SECOND, True)):
        assert run.needs_worker(db, instant) is expected
    tomorrow = local(now + DAY, time(0))
    assert run.needs_worker(db, tomorrow - SECOND)
    assert not run.needs_worker(db, tomorrow)
    run.run_once(db, now)  # asleep during the planned hour; runs after waking
    assert state(db, now)[0] == "ok"
    assert not run.needs_worker(db, tomorrow - SECOND)
    assert run.needs_worker(db, local(tomorrow))


@pytest.mark.parametrize("when", [datetime(2027, 3, 14), datetime(2027, 11, 7)])
def test_clock_change_days_use_the_local_date(db, when):
    zone = ZoneInfo("America/Los_Angeles")
    start = day.planned_start(when.date(), load_state(db)["activated_at"]).replace(tzinfo=zone)
    assert not run.needs_worker(db, start - SECOND)
    run.run_once(db, start)
    assert state(db, start)[0] == "ok"
    assert not run.needs_worker(db, start + timedelta(hours=2))
    assert not run.needs_worker(db, local(when + DAY, time(0), zone))


def test_automatic_and_one_off_update_windows_are_read_again_when_claimed(db):
    now = local(WHEN)
    assert run.needs_worker(db, now)
    set_setting("update_schedule", {"automatic": True, "time": "11:30"}, db=db)
    assert day.claim(db, now) is None
    set_setting("update_schedule", {"automatic": False, "time": "11:30", "tonight_at": (now - DAY).isoformat()}, db=db)
    assert run.needs_worker(db, now)
    set_setting("update_schedule", {"automatic": False, "time": "11:30", "tonight_at": now.isoformat()}, db=db)
    assert day.claim(db, now) is None
    assert day.claim(db, now + timedelta(minutes=30)) is not None


def test_two_processes_cannot_claim_the_same_attempt(db, workspace, agent):
    file = make_file(agent / "working" / "due.txt")
    now = local(WHEN)
    gate = workspace / "gate"
    first = child(db, workspace, "night", now=now.isoformat(), gate=str(gate))
    try:
        deadline = monotonic() + 60  # a cold import on a busy machine takes over 10 seconds
        while not gate.exists() and first.poll() is None and monotonic() < deadline:
            sleep(0.01)
        assert gate.exists()
        joined(child(db, workspace, "night", now=now.isoformat()))
        assert state(db, now)[0] == "running" and file.exists()
    finally:
        gate.with_suffix(".release").touch()
        joined(first)
    status, counts = state(db, now)
    assert status == "ok" and counts["attempt"] == counts["removed"] == 1
    assert removals(db) == [str(file)]


def test_hard_exit_then_restart_gets_only_one_retry_per_local_day(db, workspace, agent):
    file = make_file(agent / "working" / "due.txt")
    now = local(WHEN)
    for attempt in (1, 2):
        joined(child(db, workspace, "night", now=now.isoformat(), stop="moved"), 86)
        assert state(db, now)[1]["attempt"] == attempt
        assert not file.exists() and holding_folders(workspace)
    joined(child(db, workspace, "night", now=now.isoformat()))
    status, result = state(db, now)
    assert status == "ended" and result["attempt"] == 2 and result["put_back"] == 2
    assert file.exists() and not holding_folders(workspace)
    run.run_once(db, now)
    assert file.exists()
    run.run_once(db, now + DAY)
    assert state(db, now + DAY)[1]["attempt"] == 1 and not file.exists()


def test_restart_settles_held_before_a_new_night_is_due(db, workspace, agent):
    file = make_file(agent / "working" / "due.txt")
    now = local(WHEN)
    joined(child(db, workspace, "night", now=now.isoformat(), stop="moved"), 86)
    following_morning = local(now + DAY, time(0))
    joined(child(db, workspace, "night", now=following_morning.isoformat(), recover=True))
    assert state(db, following_morning) == (None, {})
    assert file.exists() and not holding_folders(workspace) and not removals(db)


def test_catchup_keeps_the_file_of_a_committed_message_and_retains_newer_marks(db, workspace, agent, monkeypatch):
    from registry.keep_store import write_keep

    thread(db)
    lost = make_file(agent / "working" / "lost.txt")
    newer = make_file(agent / "working" / "newer.txt")
    text = f"Read {lost} and {newer}."
    joined(child(db, workspace, "message_then_stop", thread=AGENT, text=text, at=STARTED.isoformat()), 86)
    assert db.execute("SELECT 1 FROM file_keeps").fetchone() is None
    at = (STARTED + DAY).isoformat()
    db.execute("INSERT INTO file_keep_entry_facts VALUES (?,?,?,?,?,?,?,?)",
               (str(newer), str(agent / "working"), 1, 0, None, None, 0, at))
    db.commit()
    write_keep(newer, kind="agent", by_id=AGENT, source="manual", db=db, at=at)
    catch_up = run.catch_up_message_links
    cached = []

    def observe_catchup(connection, now):
        catch_up(connection, now)
        cached.append(connection.execute("SELECT kept_at FROM file_keep_entry_facts WHERE path=?", (str(newer),)).fetchone()[0])

    monkeypatch.setattr(run, "catch_up_message_links", observe_catchup)
    run.run_once(db, local(SOON))
    assert cached == [at]
    assert lost.exists() and newer.exists() and removals(db) == []
    assert dict(db.execute("SELECT path,kept_at FROM file_keeps")) == {str(lost): STARTED.isoformat(), str(newer): at}


@pytest.mark.parametrize("replaced", [False, True])
def test_catchup_finds_an_older_message_flipped_after_the_watermark(db, workspace, agent, replaced):
    thread(db)
    path = make_file(agent / "working" / "flipped.txt")
    message = insert_message(AGENT, "assistant", f"Read {path}.", {"turn_id": "test-turn"},
                             created_at=STARTED.isoformat(), db=db)
    run.catch_up_message_links(db, STARTED + DAY)
    assert db.execute("SELECT 1 FROM file_keeps").fetchone() is None
    joined(child(db, workspace, "message_then_stop", thread=AGENT, flip=message), 86)
    assert db.execute("SELECT json_extract(metadata,?) FROM messages WHERE id=?",
                      (LINK_VISIBILITY_PATH, message)).fetchone()[0] == 1
    assert db.execute("SELECT 1 FROM file_keeps").fetchone() is None
    if replaced:
        from infra.message_update_state import apply_replacement

        replacement = insert_message(AGENT, "assistant", "An updated reply.",
                                     {"for_user": True, "turn_id": "replacement-turn"}, db=db)
        apply_replacement(db, AGENT, replacement, [message], "updates", (STARTED + DAY).isoformat())
        db.commit()
        assert db.execute("SELECT 1 FROM thread_updates WHERE source_id=?", (message,)).fetchone() is None
    run.run_once(db, local(SOON))
    assert path.exists() and not removals(db)
    assert db.execute("SELECT kept_at FROM file_keeps WHERE path=?", (str(path),)).fetchone()[0] == STARTED.isoformat()


def test_catchup_stops_reading_update_rows_older_than_the_keep_period(db, workspace, agent):
    from core.file_cleanup_catchup import _first_promotable
    from infra.message_update_state import register

    thread(db)
    rows = []
    for posted in (STARTED - 200 * DAY, STARTED - 100 * DAY, STARTED, STARTED + DAY):
        message = insert_message(AGENT, "assistant", "Words.", {"turn_id": "t"}, created_at=posted.isoformat(), db=db)
        register(db, message, AGENT, "reminder_fallback")
        rows.append([db.execute("SELECT rowid FROM message_update_state WHERE message_id=?", (message,)).fetchone()[0],
                     message])
    db.commit()
    run.catch_up_message_links(db, STARTED + 2 * DAY)
    assert load_state(db)["message_catchup"]["promotion"] == rows[2]
    lower = (STARTED + SECOND).isoformat()
    assert _first_promotable(db, lower, rows[2]) == rows[3]
    assert _first_promotable(db, (STARTED + 5 * DAY).isoformat(), rows[3]) == rows[3]  # Nothing newer yet.
    assert _first_promotable(db, lower, [rows[3][0], "deleted"]) == rows[3]  # Another row's now: read from the start.


def test_failed_catchup_leaves_the_watermark_and_files_intact(db, agent, monkeypatch):
    from core import file_cleanup_catchup

    thread(db)
    path = make_file(agent / "working" / "due.txt")
    insert_message(AGENT, "assistant", f"Read {path}.", {"turn_id": "test-turn"}, created_at=STARTED.isoformat(), db=db)
    db.execute("UPDATE messages SET metadata=json_remove(metadata,?)", (LINK_VISIBILITY_PATH,))
    db.commit()  # Simulate a message from before visibility was stamped.

    def unread(*args, **kwargs):
        raise PermissionError(13, "private", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(file_cleanup_catchup, "reference_cards", unread)
        run.run_once(db, local(SOON))
    assert state(db, SOON)[0] == "error"
    assert "message_catchup" not in load_state(db)
    assert path.exists() and not removals(db)
    run.run_once(db, local(SOON))
    assert state(db, SOON)[0] == "ok" and path.exists()


@pytest.mark.asyncio
async def test_nightly_tick_checks_for_recovery_then_launches_only_one_due_worker(db, monkeypatch):
    from jobs import file_cleanup_job as job, nightly

    check = run.needs_worker
    modes = []
    launches = []
    started, stopped = asyncio.Event(), asyncio.Event()

    def needs_worker(connection, _now, *, recovery_only=False):
        modes.append(recovery_only)
        return check(connection, local(WHEN), recovery_only=recovery_only)

    async def launch(recovery_only):
        launches.append(recovery_only)
        started.set()
        await stopped.wait()

    async def skip_update():
        pass

    monkeypatch.setattr(run, "needs_worker", needs_worker)
    monkeypatch.setattr(job, "_launch", launch)
    monkeypatch.setattr(job, "_TASK", None)
    monkeypatch.setattr(nightly, "_run_scheduled_update_if_due", skip_update)
    monkeypatch.setattr(nightly, "_should_run_nightly", lambda: False)
    monkeypatch.setattr(nightly, "_should_run_on_idle", lambda: False)
    monkeypatch.setattr(nightly, "CHECK_INTERVAL", 0.01)
    monkeypatch.setattr(nightly, "STARTUP_DELAY", 0)
    loop = asyncio.create_task(nightly.nightly_job_loop())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.sleep(0.04)  # More ticks while the worker still owns the slot.
        assert modes == [True, False] and launches == [False]
    finally:
        stopped.set()
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop
        if job._TASK is not None:
            await job._TASK


def test_maintenance_window_never_reads_a_cleanup_day(db, monkeypatch):
    from jobs import nightly

    now = datetime.now(timezone.utc)
    day.save(db, day.record_key(now.date()), "ok", {}, now)
    first, second = now - 2 * DAY, now - DAY
    day.save(db, first.date().isoformat(), "ok", {}, first)
    day.save(db, second.date().isoformat(), "ok", {}, second)
    db.commit()
    assert not nightly._has_run_today()
    assert nightly._kpi_window(second.date().isoformat()) == (first, second)
    assert nightly._claim_today(now.date().isoformat())
