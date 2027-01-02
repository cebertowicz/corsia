"""Exercise the shared analytics connection during concurrent use and close."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from infra import analytics_db, onboarding_events, product_events


def test_concurrent_emit_and_close_preserves_events(tmp_path, monkeypatch):
    analytics_db.close()
    monkeypatch.setattr(analytics_db, "ANALYTICS_DB_PATH", tmp_path / "analytics.duckdb")
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "0")
    start = Barrier(5)

    def write(worker):
        start.wait()
        return [product_events.record_product_event("concurrency", str(worker)) for _ in range(10)]

    def close_repeatedly():
        start.wait()
        for _ in range(5):
            analytics_db.close()

    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            writers = [pool.submit(write, worker) for worker in range(4)]
            closer = pool.submit(close_repeatedly)
            assert all(all(f.result()) for f in writers)
            closer.result()
        with analytics_db.connection() as conn:
            count = conn.execute("SELECT count(*) FROM product_events WHERE category = ?", ["concurrency"]).fetchone()[0]
        assert count == 40
    finally:
        analytics_db.close()


def test_concurrent_first_event_is_recorded_once(tmp_path, monkeypatch):
    analytics_db.close()
    monkeypatch.setattr(analytics_db, "ANALYTICS_DB_PATH", tmp_path / "analytics.duckdb")
    monkeypatch.setattr(onboarding_events, "_emitted", set())
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "0")
    start = Barrier(8)

    def emit():
        start.wait()
        onboarding_events._emit_first("concurrent_first")

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: emit(), range(8)))
        with analytics_db.connection() as conn:
            count = conn.execute(
                "SELECT count(*) FROM product_events WHERE category = ? AND action = ?",
                [onboarding_events.CATEGORY, "concurrent_first"],
            ).fetchone()[0]
        assert count == 1
    finally:
        analytics_db.close()
