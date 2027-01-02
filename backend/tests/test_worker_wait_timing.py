"""Worker wait aggregates share the request timing lifecycle."""
import asyncio
import threading
from datetime import UTC, datetime, timedelta

import pytest

from infra import analytics_db, request_timing, worker_wait_timing as timing


@pytest.fixture
def analytics(tmp_path, monkeypatch):
    monkeypatch.setattr(analytics_db, "ANALYTICS_DB_PATH", tmp_path / "analytics.duckdb")
    monkeypatch.delenv("CORSIA_ANALYTICS_DISABLE", raising=False)
    analytics_db._reset_for_tests()
    request_timing._reset_for_tests()  # Earlier tests' requests stay pending; a flush here would store them.
    yield analytics_db.get_db()
    request_timing._reset_for_tests()
    analytics_db._reset_for_tests()


@pytest.mark.asyncio
async def test_request_timing_owns_worker_flush_and_retention(analytics):
    now = datetime.now(UTC)
    old = (now.date() - timedelta(days=timing.RETENTION_DAYS + 1)).isoformat()
    analytics.execute("INSERT INTO worker_wait_daily VALUES (?, 'failed', 1, 1, 1, [1])", (old,))
    timing.record_worker_wait(.01, "assigned")
    await request_timing.flush_pending()
    assert analytics.execute("SELECT count(*) FROM worker_wait_daily WHERE outcome = 'assigned'").fetchone()[0] == 1
    assert analytics.execute("SELECT count(*) FROM worker_wait_daily WHERE day = ?", (old,)).fetchone()[0] == 1
    request_timing.prune_retention(now)
    assert analytics.execute("SELECT count(*) FROM worker_wait_daily WHERE day = ?", (old,)).fetchone()[0] == 0


@pytest.mark.asyncio
async def test_persistence_merge_retention_and_no_slow_rows(analytics):
    old = (datetime.now(UTC).date() - timedelta(days=timing.RETENTION_DAYS + 1)).isoformat()
    edge = (datetime.now(UTC).date() - timedelta(days=timing.RETENTION_DAYS)).isoformat()
    for day in (old, edge):
        analytics.execute("INSERT INTO worker_wait_daily VALUES (?, 'failed', 1, 1, 1, [1])", (day,))
    timing.record_worker_wait(.001, "assigned")
    await request_timing.flush_pending()
    timing.record_worker_wait(.004, "assigned")
    timing.record_worker_wait(.02, "cancelled")
    await request_timing.flush_pending()
    request_timing.prune_retention()
    rows = analytics.execute("SELECT outcome, count, sum_ms, max_ms, buckets FROM worker_wait_daily ORDER BY day, outcome").fetchall()
    assert rows[0][:4] == ("failed", 1, 1, 1)
    assert rows[1][:4] == ("assigned", 2, 5, 4)
    assert sum(rows[1][4]) == 2
    assert rows[2][:4] == ("cancelled", 1, 20, 20)
    assert analytics.execute("SELECT count(*) FROM request_slow").fetchone()[0] == 0
    assert "worker_wait_ms" not in [r[1] for r in analytics.execute("PRAGMA table_info('request_slow')").fetchall()]


@pytest.mark.asyncio
async def test_disabled_never_starts_and_drops_pending(analytics, monkeypatch):
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "1")
    timing.record_worker_wait(.1, "assigned")
    assert not timing._pending
    monkeypatch.delenv("CORSIA_ANALYTICS_DISABLE")
    timing.record_worker_wait(.1, "failed")
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "1")
    await request_timing.flush_pending()
    assert analytics.execute("SELECT count(*) FROM worker_wait_daily").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_write_is_off_loop_and_shutdown_waits_for_it(analytics, monkeypatch):
    started, release = threading.Event(), threading.Event()
    original = timing._write_batch
    def blocking(batch):
        started.set()
        assert release.wait(5)
        original(batch)
    monkeypatch.setattr(timing, "_write_batch", blocking)
    timing.record_worker_wait(.1, "timed_out")
    monkeypatch.setattr(request_timing, "_FLUSH_SECONDS", .001)
    flushing = request_timing.start_flush_loop()
    assert await asyncio.to_thread(started.wait, 5)
    timing.record_worker_wait(.2, "failed")
    flushing.cancel()
    await asyncio.sleep(0)
    assert not flushing.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await flushing
    assert analytics.execute("SELECT count(*) FROM worker_wait_daily").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_failed_flush_is_bounded_and_reported(analytics, monkeypatch, caplog):
    def fail(batch):
        raise RuntimeError("write failed")
    monkeypatch.setattr(timing, "_write_batch", fail)
    before = timing.flush_failures
    timing.record_worker_wait(.1, "failed")
    await request_timing.flush_pending()
    assert timing.flush_failures == before + 1
    assert not timing._pending
    assert "write failed" in caplog.text


@pytest.mark.asyncio
async def test_invalid_values_do_not_start_task(monkeypatch):
    monkeypatch.delenv("CORSIA_ANALYTICS_DISABLE", raising=False)
    for duration, outcome in [(1, "other"), (float('nan'), "failed"), (float('inf'), "failed")]:
        with pytest.raises(ValueError):
            timing.record_worker_wait(duration, outcome)
    assert not timing._pending
