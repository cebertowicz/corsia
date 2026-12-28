from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def test_tonight_is_due_only_inside_its_one_hour_window():
    from automation.update_schedule import possible_trigger, should_drop_tonight

    now = datetime(2026, 10, 14, 3, 30, tzinfo=timezone.utc)
    schedule = {"automatic": False, "time": "03:00", "tonight_at": "2026-10-14T03:00:00+00:00"}

    assert possible_trigger(schedule, now=now, attempted_today=False) == "tonight"
    assert not should_drop_tonight(schedule, now=now)
    assert should_drop_tonight(schedule, now=now + timedelta(minutes=30))


def test_tonight_always_uses_the_current_schedule_minute():
    from automation.update_schedule import possible_trigger

    schedule = {
        "automatic": False,
        "time": "04:00",
        "tonight_at": "2026-10-14T03:00:00+00:00",
    }
    at_old_minute = datetime(2026, 10, 14, 3, 10, tzinfo=timezone.utc)
    at_new_minute = datetime(2026, 10, 14, 4, 10, tzinfo=timezone.utc)

    assert possible_trigger(schedule, now=at_old_minute, attempted_today=False) is None
    assert possible_trigger(schedule, now=at_new_minute, attempted_today=False) == "tonight"


def test_claim_tonight_keeps_a_patch_written_after_the_tick_read(isolated_db):
    from automation.update_schedule import claim_tonight, update_schedule_patch
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 2, 30, tzinfo=timezone.utc)
    update_schedule_patch({"tonight": True}, now=now, user_id="steve")
    tick_schedule = get_update_schedule(include_owner=True)
    update_schedule_patch(
        {"automatic": True, "time": "04:00"}, now=now, user_id="steve"
    )

    assert not claim_tonight(tick_schedule)

    updated = get_update_schedule()
    assert updated["automatic"] is True
    assert updated["time"] == "04:00"
    assert updated["tonight_at"] is not None


def test_automatic_runs_once_in_its_local_hour_after_no_update_attempt():
    from automation.update_schedule import possible_trigger

    schedule = {"automatic": True, "time": "03:00", "tonight_at": None}
    at_three = datetime(2026, 10, 14, 3, 45, tzinfo=timezone.utc)

    assert possible_trigger(schedule, now=at_three, attempted_today=False) == "automatic"
    assert possible_trigger(schedule, now=at_three, attempted_today=True) is None
    assert possible_trigger(schedule, now=at_three.replace(hour=4), attempted_today=False) is None


def test_automatic_waits_for_the_exact_minute_it_shows():
    from automation.update_schedule import possible_trigger

    schedule = {"automatic": True, "time": "03:45", "tonight_at": None}
    at = datetime(2026, 10, 14, 3, 0, tzinfo=timezone.utc)

    assert possible_trigger(schedule, now=at, attempted_today=False) is None
    assert possible_trigger(schedule, now=at.replace(minute=45), attempted_today=False) == "automatic"
    assert possible_trigger(schedule, now=at.replace(hour=4, minute=30), attempted_today=False) == "automatic"
    assert possible_trigger(schedule, now=at.replace(hour=4, minute=45), attempted_today=False) is None


@pytest.mark.parametrize("old_time,new_time", [("22:00", "02:00"), ("23:30", "23:45")])
def test_editing_time_recomputes_a_pending_tonight_choice(isolated_db, old_time, new_time):
    from automation.update_schedule import update_schedule_patch
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 21, 0, tzinfo=timezone.utc)
    update_schedule_patch({"time": old_time, "tonight": True}, now=now, user_id="steve")
    update_schedule_patch({"time": new_time}, now=now, user_id="steve")

    pending = get_update_schedule()["tonight_at"]
    assert pending is not None
    assert datetime.fromisoformat(pending).astimezone(now.tzinfo).strftime("%H:%M") == new_time


def test_update_schedule_rejects_noncanonical_time_without_persisting(isolated_db):
    import asyncio

    from api.system_admin import update_schedule
    from automation.update_schedule import update_schedule_patch
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    update_schedule_patch({"time": "04:05"}, now=now, user_id="steve")

    with pytest.raises(Exception) as raised:
        asyncio.run(
            update_schedule(
                {"time": "1:000"},
                user={"id": "steve", "token_kind": "session"},
            )
        )

    assert getattr(raised.value, "status_code", None) == 400
    assert get_update_schedule()["time"] == "04:05"


def test_valid_schedule_time_round_trips_to_nightly_read(isolated_db):
    from automation.update_schedule import possible_trigger, update_schedule_patch
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 4, 5, tzinfo=timezone.utc)
    update_schedule_patch({"automatic": True, "time": "04:05"}, now=now, user_id="steve")

    schedule = get_update_schedule(include_owner=True)
    assert schedule["time"] == "04:05"
    assert possible_trigger(schedule, now=now, attempted_today=False) == "automatic"


def test_turning_tonight_off_clears_the_pending_choice(isolated_db):
    from automation.update_schedule import update_schedule_patch
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    update_schedule_patch({"tonight": True}, now=now, user_id="steve")
    update_schedule_patch({"tonight": False}, now=now, user_id="steve")

    assert get_update_schedule()["tonight_at"] is None


def test_an_upgrade_preserves_existing_update_operations():
    from infra.database_migrations import migrate_to_current
    from infra.schema import SCHEMA_VERSION
    from tests.v041_database import v041_database

    db = v041_database()
    db.execute(
        "INSERT INTO self_restart_requests (id,status,kind,requested_at) "
        "VALUES ('legacy', 'complete', 'update', '2026-10-14T03:00:00+00:00')"
    )
    db.commit()

    migrate_to_current(db, SCHEMA_VERSION)

    row = db.execute("SELECT status,kind,requested_at FROM self_restart_requests WHERE id='legacy'").fetchone()
    assert tuple(row) == ("complete", "update", "2026-10-14T03:00:00+00:00")
    indexes = {row[1] for row in db.execute("PRAGMA index_list(self_restart_requests)")}
    assert "idx_self_restart_requests_update_attempts" in indexes


def _operation_table() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE self_restart_requests ("
        "id TEXT PRIMARY KEY, requester_thread_id TEXT, requester_user TEXT, from_sha TEXT, "
        "branch TEXT, reason TEXT, kind TEXT, trigger TEXT, target_version TEXT, "
        "changes TEXT, outcome_seen_at TEXT, status TEXT, phase TEXT, requested_at TEXT, "
        "cutoff_at TEXT, updated_at TEXT, settled_at TEXT, deployed_sha TEXT, error TEXT, "
        "failure_code TEXT, failure_detail TEXT)"
    )
    db.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    db.execute(
        "CREATE TABLE auth_tokens (token_hash TEXT PRIMARY KEY, user_id TEXT, kind TEXT, "
        "label TEXT, created_at TEXT, expires_at TEXT)"
    )
    db.execute("INSERT INTO users (id) VALUES ('steve')")
    return db


def test_attempted_today_uses_local_update_acquisition_date():
    db = _operation_table()
    local_now = datetime(2026, 10, 14, 3, 15, tzinfo=timezone.utc)
    db.execute(
        "INSERT INTO self_restart_requests (id,kind,status,requested_at) VALUES (?, 'update', 'complete', ?)",
        ("b" * 32, (local_now - timedelta(minutes=30)).isoformat()),
    )
    db.commit()

    from automation.update_schedule import update_attempted_today

    assert update_attempted_today(now=local_now, db=db)
    assert not update_attempted_today(now=local_now + timedelta(days=1), db=db)


def test_lifecycle_service_tokens_are_revoked_at_every_terminal_path():
    from automation import self_restart
    from infra import accounts, token_admin

    db = _operation_table()

    def acquire() -> tuple[str, str]:
        operation_id = self_restart.try_acquire(
            None, "steve", None, None, "update", kind="update", db=db
        )
        assert operation_id is not None
        return operation_id, token_admin.issue_lifecycle_service_token("steve", operation_id)

    completed, completed_token = acquire()
    assert self_restart.transition_operation(completed, expected="holding", target="resuming", db=db)
    assert self_restart.complete_operation(completed, db=db)
    assert accounts.resolve_token(completed_token, db=db) is None

    failed, failed_token = acquire()
    assert self_restart.abort_operation(failed, error="launch failed", failure_code="launch_failed", db=db)
    assert accounts.resolve_token(failed_token, db=db) is None

    cancelled, cancelled_token = acquire()
    assert self_restart.abort_operation(cancelled, error="cancelled", cancelled=True, db=db)
    assert accounts.resolve_token(cancelled_token, db=db) is None

    abandoned, abandoned_token = acquire()
    db.execute(
        "UPDATE self_restart_requests SET phase=NULL, requested_at=? WHERE id=?",
        ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), abandoned),
    )
    db.commit()
    assert self_restart.clear_stale_in_flight(db=db) == 1
    assert accounts.resolve_token(abandoned_token, db=db) is None
    stored = db.execute("SELECT * FROM self_restart_requests WHERE id=?", (abandoned,)).fetchone()
    assert abandoned_token not in " ".join(str(value) for value in stored)


def test_scheduled_launch_keeps_lifecycle_token_out_of_observable_output(
    isolated_db, monkeypatch, tmp_path, newer_build_available
):
    import asyncio
    from unittest.mock import AsyncMock

    from api import restart_shell, settings_restart, system_admin
    from infra import accounts, config, product_events, token_admin
    from infra.database import get_db

    monkeypatch.setattr(config, "LOGS_DIR", tmp_path)
    restart_log = tmp_path / "restart.log"
    emitted_events = []
    minted_tokens = []
    launch_environment = {}
    issue_token = token_admin.issue_lifecycle_service_token

    def capture_token(user_id, operation_id):
        token = issue_token(user_id, operation_id)
        minted_tokens.append(token)
        return token

    class Process:
        def poll(self):
            return None

        def wait(self):
            return 0

    def fake_popen(_command, *, stdout, **kwargs):
        launch_environment.update(kwargs["env"])
        stdout.write("detached lifecycle started\n")
        stdout.flush()
        return Process()

    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setenv("CORSIA_DRAIN_MAX_WAIT", "999999")
    monkeypatch.setattr(token_admin, "issue_lifecycle_service_token", capture_token)
    monkeypatch.setattr(
        product_events,
        "emit_product_event",
        lambda *args, **kwargs: emitted_events.append((args, kwargs)),
    )
    monkeypatch.setattr(settings_restart, "_check_update_backup_room", AsyncMock())
    monkeypatch.setattr(settings_restart, "_prepare_owned_release", AsyncMock())
    monkeypatch.setattr(settings_restart, "_begin_settings_drain", AsyncMock())
    monkeypatch.setattr(system_admin, "_restart_log_path", lambda _name: restart_log)
    monkeypatch.setattr(restart_shell.subprocess, "Popen", fake_popen)

    operation_id, _process = asyncio.run(
        system_admin.launch_update({"id": "steve"}, None, "automatic", port=1957)
    )

    assert len(minted_tokens) == 1
    from infra import drain
    from infra.accounts import SERVICE_TTL

    assert launch_environment["CORSIA_DRAIN_MAX_WAIT"] == str(drain.drain_wait_seconds())
    assert SERVICE_TTL > timedelta(seconds=drain.drain_wait_seconds() + 30)
    token = minted_tokens[0]
    connection = get_db()
    try:
        row = connection.execute(
            "SELECT * FROM self_restart_requests WHERE id=?", (operation_id,)
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    assert token not in " ".join(str(value) for value in row)
    assert token not in repr(emitted_events)
    assert token.encode() not in settings_restart._update_log_path(operation_id).read_bytes()


def test_drain_cap_and_service_token_cover_the_full_authenticated_shell_span(monkeypatch):
    """Keep the token proof tied to the backend and shell values it actually uses."""
    from infra import drain

    root = Path(__file__).resolve().parents[2]
    drain_source = (root / "backend" / "infra" / "drain.py").read_text()
    accounts_source = (root / "backend" / "infra" / "accounts.py").read_text()
    shell_source = (root / "scripts" / "corsia.d" / "runtime.sh").read_text()

    backend_cap = int(re.search(r"MAX_DRAIN_WAIT_SECONDS = (\d+)", drain_source).group(1))
    shell_cap = int(re.search(r'\[ "\$max_wait" -gt (\d+) \]', shell_source).group(1))
    service_ttl = int(re.search(r"SERVICE_TTL = timedelta\(hours=(\d+)\)", accounts_source).group(1)) * 3600
    last_poll_timeout = int(re.search(
        r'if ! _capture loopback_curl -sf --max-time (\d+) "\$drain_url"; then', shell_source
    ).group(1))
    hard_cap_timeout = int(re.search(
        r'hard_cap_response=\$\(loopback_curl -sf --max-time (\d+)', shell_source
    ).group(1))
    # The options may run onto continued lines, but not past the end of the command.
    terminal_cancel_timeout = int(re.search(
        r'loopback_curl -sf --max-time (\d+)(?:[^\\\n]|\\\n)*? -X DELETE ', shell_source
    ).group(1))

    monkeypatch.setenv("CORSIA_DRAIN_MAX_WAIT", str(backend_cap + 1))
    assert drain.drain_wait_seconds() == backend_cap
    assert shell_cap == backend_cap
    assert backend_cap + last_poll_timeout + hard_cap_timeout + terminal_cancel_timeout < service_ttl


def test_scheduled_outcome_is_marked_once_across_devices():
    from automation.update_outcome import mark_outcome_seen

    db = _operation_table()
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO self_restart_requests (id,kind,trigger,status,requested_at,updated_at) "
        "VALUES (?, 'update', 'automatic', 'complete', ?, ?)",
        ("a" * 32, now, now),
    )
    db.commit()

    assert mark_outcome_seen("a" * 32, db=db) is True
    assert mark_outcome_seen("a" * 32, db=db) is True


def test_schedule_skips_remote_update_status_when_no_trigger_can_be_due(monkeypatch):
    import asyncio

    from infra import db_async, settings, update_status
    from jobs.nightly import _run_scheduled_update_if_due

    async def run_in_db(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(
        settings,
        "get_update_schedule",
        lambda **_kwargs: {"automatic": False, "time": "03:00", "tonight_at": None},
    )
    monkeypatch.setattr(db_async, "run_in_db", run_in_db)
    monkeypatch.setattr(update_status, "update_status", lambda _refresh: pytest.fail("must not fetch"))

    assert asyncio.run(_run_scheduled_update_if_due(datetime(2026, 10, 14, 1, tzinfo=timezone.utc))) is None


def test_due_tonight_without_an_available_update_consumes_the_choice(
    isolated_db, monkeypatch
):
    import asyncio
    from types import SimpleNamespace

    from automation import update_failure_notice, update_schedule
    from infra import update_status
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch(
        {"tonight": True}, now=scheduled_at, user_id="steve"
    )
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": False}),
    )
    notices = []
    monkeypatch.setattr(
        update_failure_notice,
        "tell_scheduled_lapse_detached",
        lambda *args, **kwargs: notices.append((args, kwargs)),
    )

    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    assert get_update_schedule()["tonight_at"] is None
    assert notices == []


@pytest.mark.parametrize("available", [None, pytest.param(RuntimeError("status unavailable"), id="check-failed")])
def test_unavailable_or_failed_check_preserves_tonight_without_a_row(
    isolated_db, monkeypatch, available
):
    import asyncio
    from types import SimpleNamespace

    from automation import update_schedule
    from infra import update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    pending = get_update_schedule()["tonight_at"]
    if isinstance(available, BaseException):
        monkeypatch.setattr(update_status, "update_status", lambda _refresh: (_ for _ in ()).throw(available))
    else:
        monkeypatch.setattr(
            update_status,
            "update_status",
            lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": available}),
        )

    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    assert get_update_schedule()["tonight_at"] == pending
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 0
    finally:
        connection.close()


def test_missed_tonight_window_notifies_once_without_a_row_or_status_check(isolated_db, monkeypatch):
    import asyncio

    from automation import update_failure_notice, update_schedule
    from infra import update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    monkeypatch.setattr(update_status, "update_status", lambda _refresh: pytest.fail("must not fetch"))
    notices = []
    monkeypatch.setattr(
        update_failure_notice,
        "tell_scheduled_lapse_detached",
        lambda *args, **kwargs: notices.append((args, kwargs)),
    )

    now = scheduled_at.replace(hour=4)
    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    assert get_update_schedule()["tonight_at"] is None
    assert asyncio.run(_run_scheduled_update_if_due(now + timedelta(minutes=5))) is None
    assert len(notices) == 1
    assert "did not run" in notices[0][0][1]
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 0
    finally:
        connection.close()


def test_missing_owner_clears_tonight_and_automatic_and_notifies_once(isolated_db, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from automation import update_failure_notice, update_schedule
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch(
        {"automatic": True, "tonight": True}, now=scheduled_at, user_id="missing"
    )
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: None)
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True}),
    )
    notices = []
    monkeypatch.setattr(
        update_failure_notice,
        "tell_scheduled_lapse_detached",
        lambda *args, **kwargs: notices.append((args, kwargs)),
    )

    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    schedule = get_update_schedule()
    assert schedule["tonight_at"] is None
    assert schedule["automatic"] is False
    assert len(notices) == 1
    assert "no longer exists" in notices[0][0][1]
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 0
    finally:
        connection.close()


def test_due_tonight_claims_once_before_the_scheduled_launch(isolated_db, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from api import system_admin
    from automation import update_schedule
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True, "target_version": "1.2.3"}),
    )
    launches = []

    async def launch(_user, _token, trigger, *, port, claim):
        launches.append((trigger, port))
        connection = get_db()
        try:
            assert claim(connection)
        finally:
            connection.close()
        return "a" * 32, object()

    monkeypatch.setattr(system_admin, "launch_update", launch)

    assert asyncio.run(_run_scheduled_update_if_due(now)) == "a" * 32
    assert get_update_schedule()["tonight_at"] is None
    assert launches == [("tonight", 1957)]
    assert asyncio.run(_run_scheduled_update_if_due(now + timedelta(minutes=5))) is None
    assert launches == [("tonight", 1957)]


@pytest.mark.parametrize(
    ("status", "detail"), [(409, "update_not_available"), (503, "update_check_failed")]
)
def test_scheduled_tick_skips_a_refused_update_without_claiming_tonight(
    isolated_db, monkeypatch, status, detail
):
    """A pre-drain refusal is a skipped tick, not a failed one.

    The cached check that opens the tick can say a build is available while the
    fresh probe inside the acquire finds none. The acquire refuses before it
    claims, so Tonight and today's record must stand for a later try, and the
    nightly job must not report an unexpected failure.
    """
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    from api import system_admin
    from automation import update_schedule
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs import nightly

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True, "target_version": "1.2.3"}),
    )
    tick_logs = MagicMock()
    monkeypatch.setattr(update_schedule, "logger", tick_logs)
    nightly_logs = MagicMock()
    monkeypatch.setattr(nightly, "logger", nightly_logs)

    async def refuse(*_args, **_kwargs):
        raise HTTPException(status, detail)

    monkeypatch.setattr(system_admin, "launch_update", refuse)

    assert asyncio.run(nightly._run_scheduled_update_if_due(now)) is None

    assert get_update_schedule()["tonight_at"] is not None
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 0
    finally:
        connection.close()
    assert update_schedule.update_attempted_today(now=now) is False
    assert tick_logs.exception.call_count == 0
    assert tick_logs.warning.call_count == 1
    assert nightly_logs.exception.call_count == 0


def test_scheduled_tick_still_reports_another_launch_failure(isolated_db, monkeypatch):
    """Only a pre-drain refusal is a skip; any other launch failure stays visible."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    from api import system_admin
    from automation import update_schedule
    from infra import accounts, update_status
    from jobs import nightly

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True, "target_version": "1.2.3"}),
    )
    nightly_logs = MagicMock()
    monkeypatch.setattr(nightly, "logger", nightly_logs)

    async def refuse(*_args, **_kwargs):
        raise HTTPException(409, {"code": "disk_space", "needed_bytes": 13, "free_bytes": 8})

    monkeypatch.setattr(system_admin, "launch_update", refuse)

    assert asyncio.run(nightly._run_scheduled_update_if_due(now)) is None
    assert nightly_logs.exception.call_count == 1


def test_due_tonight_launches_when_the_packaged_manifest_is_newer(isolated_db, monkeypatch, tmp_path):
    import asyncio
    import json

    from api import system_admin
    from automation import update_schedule
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch({"tonight": True}, now=scheduled_at, user_id="steve")
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    bundle = tmp_path / "CORSIA.app"
    resource = bundle / "Contents" / "Resources" / "updater-endpoint.json"
    resource.parent.mkdir(parents=True)
    resource.write_text('{"endpoint": "https://updates.example.test/latest.json"}')

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"version": "1.1.0", "platforms": {"darwin-aarch64": {}}}).encode()

    # This test supplies a fully stubbed packaged-install feed and exercises
    # real-install scheduling behavior, not test-environment isolation.
    monkeypatch.setenv("CORSIA_TEST_MODE", "0")
    update_status.invalidate_cache()
    monkeypatch.setattr(update_status.platform_paths, "app_bundle_root", lambda: bundle)
    monkeypatch.setattr(update_status, "_bundle_current_version", lambda: "1.0.0")
    monkeypatch.setattr(update_status, "_tauri_platform_key", lambda: "darwin-aarch64")
    monkeypatch.setattr(update_status, "urlopen", lambda _endpoint, **_kwargs: Response())
    launches = []

    async def launch(_user, _token, trigger, *, port, claim):
        launches.append((trigger, port))
        connection = get_db()
        try:
            assert claim(connection)
        finally:
            connection.close()
        return "a" * 32, object()

    monkeypatch.setattr(system_admin, "launch_update", launch)

    assert asyncio.run(update_schedule.run_scheduled_tick(now)) == "a" * 32
    assert get_update_schedule()["tonight_at"] is None
    assert launches == [("tonight", 1957)]


@pytest.mark.asyncio
async def test_lost_tonight_claim_creates_no_row_or_launch(isolated_db, monkeypatch, newer_build_available):
    from pathlib import Path
    from unittest.mock import AsyncMock

    from api import settings_restart
    from infra.database import get_db

    launch = AsyncMock()
    monkeypatch.setattr(settings_restart, "_launch_settings_restart", launch)
    monkeypatch.setattr(settings_restart, "_check_update_backup_room", AsyncMock())
    monkeypatch.setattr(settings_restart, "_prepare_owned_release", AsyncMock())
    monkeypatch.setattr(settings_restart, "_begin_settings_drain", AsyncMock())

    assert await settings_restart.prelaunch_settings_restart(
        {"id": "steve"},
        "update",
        Path("/unused"),
        {},
        ["restart"],
        lambda name: Path(name),
        caller_token="human",
        claim=lambda _connection: False,
        trigger="tonight",
    ) is None

    connection = get_db()
    try:
        rows = [dict(row) for row in connection.execute(
            "SELECT status, phase, conductor_told_at FROM self_restart_requests"
        ).fetchall()]
    finally:
        connection.close()
    assert rows == []
    launch.assert_not_awaited()


def test_refused_acquire_keeps_tonight_without_an_operation_row(isolated_db, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from api import settings_restart
    from automation import update_schedule
    from fastapi import HTTPException
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch(
        {"tonight": True}, now=scheduled_at, user_id="steve"
    )
    pending = get_update_schedule()["tonight_at"]
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True, "target_version": "1.2.3"}),
    )
    monkeypatch.setattr(
        settings_restart,
        "_acquire_settings_restart",
        AsyncMock(side_effect=HTTPException(409, "A restart is already in flight.")),
    )

    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    assert get_update_schedule()["tonight_at"] == pending
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 0
    finally:
        connection.close()


def test_prepare_failure_after_tonight_claim_does_not_retry_in_the_same_window(
    isolated_db, monkeypatch
):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from api import settings_restart
    from automation import update_schedule
    from fastapi import HTTPException
    from infra import accounts, update_status
    from infra.database import get_db
    from infra.settings import get_update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    scheduled_at = datetime(2026, 10, 14, 2, 0, tzinfo=timezone.utc)
    now = scheduled_at.replace(hour=3, minute=10)
    update_schedule.update_schedule_patch(
        {"tonight": True}, now=scheduled_at, user_id="steve"
    )
    monkeypatch.setenv("BACKEND_PORT", "1957")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    # Acquisition stamps from its own fresh probe, so the stand-in carries the fields it reads.
    monkeypatch.setattr(
        update_status,
        "update_status",
        lambda _refresh: SimpleNamespace(
            to_dict=lambda: {"available": True, "target_version": "1.2.3"},
            available=True,
            error=None,
            target_version="1.2.3",
            changes=None,
        ),
    )
    monkeypatch.setattr(settings_restart, "_check_update_backup_room", AsyncMock())

    def fail_prepare(*_args):
        failure = HTTPException(409, "Update preparation failed")
        setattr(failure, "update_failure_code", "build_failed")
        raise failure

    monkeypatch.setattr(settings_restart, "_prepare_current_release", fail_prepare)

    assert asyncio.run(_run_scheduled_update_if_due(now)) is None
    assert get_update_schedule()["tonight_at"] is None
    connection = get_db()
    try:
        rows = [
            dict(row)
            for row in connection.execute(
                "SELECT status, failure_code FROM self_restart_requests"
            ).fetchall()
        ]
    finally:
        connection.close()
    assert rows == [{"status": "failed", "failure_code": "build_failed"}]
    assert asyncio.run(_run_scheduled_update_if_due(now + timedelta(minutes=5))) is None
    connection = get_db()
    try:
        assert connection.execute("SELECT COUNT(*) FROM self_restart_requests").fetchone()[0] == 1
    finally:
        connection.close()


def test_nightly_delegates_to_the_one_scheduled_tick_owner(monkeypatch):
    import asyncio

    from automation import update_schedule
    from jobs.nightly import _run_scheduled_update_if_due

    seen = []

    async def tick(now):
        seen.append(now)
        return "c" * 32

    monkeypatch.setattr(update_schedule, "run_scheduled_tick", tick)
    now = datetime(2026, 10, 14, 3, 10, tzinfo=timezone.utc)
    assert asyncio.run(_run_scheduled_update_if_due(now)) == "c" * 32
    assert seen == [now]


def test_invalid_scheduled_port_logs_and_preserves_schedule(isolated_db, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from automation import update_schedule
    from infra import accounts, update_status
    from infra.settings import get_update_schedule

    now = datetime(2026, 10, 14, 3, 10, tzinfo=timezone.utc)
    update_schedule.update_schedule_patch({"tonight": True}, now=now.replace(hour=2), user_id="steve")
    pending = get_update_schedule()["tonight_at"]
    monkeypatch.setenv("BACKEND_PORT", "bad")
    monkeypatch.setattr(accounts, "get_user", lambda _user_id: {"id": "steve"})
    monkeypatch.setattr(update_status, "update_status", lambda _refresh: SimpleNamespace(to_dict=lambda: {"available": True}))

    assert asyncio.run(update_schedule.run_scheduled_tick(now)) is None
    assert get_update_schedule()["tonight_at"] == pending
