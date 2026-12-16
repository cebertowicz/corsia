"""Nightly idle detection preserves message timestamps without blocking the loop."""

import asyncio
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from jobs import nightly


def test_idle_query_preserves_max_and_uses_index(isolated_db, monkeypatch):
    connection = sqlite3.connect(isolated_db)
    connection.row_factory = sqlite3.Row
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    statements = []
    connection.set_trace_callback(statements.append)

    class Connection:
        def execute(self, sql):
            return connection.execute(sql)

        def close(self):
            pass

    monkeypatch.setattr(nightly, "get_db", lambda: Connection())
    assert nightly._get_last_activity_time() is None
    connection.executemany(
        "INSERT INTO threads (id, user_id, created_at, updated_at) VALUES (?, 'user', '2026', '2026')",
        [("thread-a",), ("thread-b",)],
    )
    connection.executemany(
        "INSERT INTO messages (id, thread_id, role, content, created_at) VALUES (?, ?, 'user', '', ?)",
        [("a", "thread-a", "2026-01-03T00:00:00Z"),
         ("b", "thread-b", "2026-01-02T00:00:00Z"),
         ("c", "thread-a", "2026-01-01T00:00:00Z")],
    )
    assert nightly._get_last_activity_time() == datetime(2026, 1, 3, tzinfo=timezone.utc)
    connection.execute(
        "INSERT INTO messages (id, thread_id, role, content, created_at) "
        "VALUES ('d', 'orphan', 'user', '', '2026-01-04T00:00:00Z')"
    )
    assert nightly._get_last_activity_time() == datetime(2026, 1, 4, tzinfo=timezone.utc)
    query = statements[-1]
    details = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + query)]
    assert not any("SCAN messages" in detail for detail in details), details
    assert any("SEARCH messages" in detail for detail in details), details
    connection.close()


@pytest.mark.asyncio
async def test_loop_db_reads_are_off_event_loop(monkeypatch):
    event_thread = threading.get_ident()
    reads = []
    sleeps = 0

    def has_run():
        reads.append(("day", threading.get_ident()))
        return False

    def last_activity():
        reads.append(("idle", threading.get_ident()))
        return None

    async def sleep(_):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 2:
            raise asyncio.CancelledError

    async def scheduled_update():
        pass

    async def job():
        pass

    monkeypatch.setattr(nightly, "_has_run_today", has_run)
    monkeypatch.setattr(nightly, "_get_last_activity_time", last_activity)
    monkeypatch.setattr(nightly, "NIGHTLY_HOUR", (datetime.now().hour + 1) % 24)
    monkeypatch.setattr(nightly, "_run_scheduled_update_if_due", scheduled_update)
    monkeypatch.setattr(nightly, "_run_job_safely", job)
    monkeypatch.setattr(nightly.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await nightly.nightly_job_loop()
    assert [name for name, _ in reads] == ["day", "day", "idle"]
    assert all(thread != event_thread for _, thread in reads)
