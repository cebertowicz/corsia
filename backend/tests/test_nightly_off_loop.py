"""Nightly writes run off the loop and finish across cancellation."""

import asyncio
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from jobs import nightly


def _status(path):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT status FROM fact_extraction_runs WHERE run_date = ?", (day,)
        ).fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("point", ["claim", "sweep", "terminal"])
async def test_cancellation_joins_writes(isolated_db, monkeypatch, point):
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    started = asyncio.Event()
    release = threading.Event()
    threads = {}
    claim = nightly._claim_today
    record = nightly._record_maintenance_terminal

    def wait_at(name):
        threads[name] = threading.get_ident()
        if point == name:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(10)

    def wrapped_claim(day):
        wait_at("claim")
        return claim(day)

    def wrapped_record(day, status, *, error):
        wait_at("terminal")
        return record(day, status, error=error)

    def sweep():
        if point == "sweep":
            loop.call_soon_threadsafe(started.set)
            assert release.wait(10)

    monkeypatch.setattr(nightly, "_claim_today", wrapped_claim)
    monkeypatch.setattr(nightly, "_record_maintenance_terminal", wrapped_record)
    monkeypatch.setattr("core.thread_lifecycle.run_lifecycle_retention", sweep)
    task = asyncio.create_task(nightly._run_job_safely())
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel("test cancellation")
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError, match="test cancellation"):
            await task
    finally:
        release.set()
    assert set(threads) == {"claim", "terminal"}
    assert all(ident != loop_thread for ident in threads.values())
    # Cancellation during the terminal write does not rewrite an already
    # completed sweep's disposition.
    assert _status(isolated_db) == (("ok",) if point == "terminal" else ("cancelled",))


@pytest.mark.asyncio
async def test_cancelled_losing_claim_does_not_replace_other_run(isolated_db, monkeypatch):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert nightly._claim_today(day)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    original = nightly._claim_today

    def claim(day):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)
        return original(day)

    monkeypatch.setattr(nightly, "_claim_today", claim)
    task = asyncio.create_task(nightly._run_job_safely())
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert _status(isolated_db) == ("running",)
