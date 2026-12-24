"""Tests for aggregate-only request timing instrumentation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import duckdb
import pytest

from infra import request_timing
from infra.db_async import run_in_db, run_off_db


@pytest.fixture(autouse=True)
def _clear_timing_state():
    request_timing._reset_for_tests()
    yield
    request_timing._reset_for_tests()


def test_histogram_percentiles_interpolate_fixed_buckets():
    buckets = [0] * len(request_timing.BUCKET_UPPERS)
    buckets[0], buckets[1] = 2, 2
    assert request_timing.bucket_percentile(buckets, 0.5) == pytest.approx(1.0)
    assert request_timing.bucket_percentile(buckets, 0.95) == pytest.approx(1.9)


def test_route_template_never_uses_raw_path_ids():
    scope = {"path": "/api/threads/secret-id", "route": SimpleNamespace(path="/api/threads/{thread_id}")}
    assert request_timing.route_template(scope) == "/api/threads/{thread_id}"
    assert request_timing.route_template({"path": "/secret-id"}) == "<unmatched>"


@pytest.mark.asyncio
async def test_middleware_preserves_streaming_and_adds_server_timing(monkeypatch):
    recorded = []
    monkeypatch.setattr(request_timing.RequestTimingMiddleware, "_record", lambda *args: recorded.append(args))

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"one", "more_body": True})
        await send({"type": "http.response.body", "body": b"two", "more_body": False})

    sent = []

    async def send(message):
        sent.append(message)

    await request_timing.RequestTimingMiddleware(app)(
        {"type": "http", "method": "GET", "route": SimpleNamespace(path="/stream")}, None, send
    )
    assert [item["body"] for item in sent[1:]] == [b"one", b"two"]
    assert any(name == b"server-timing" for name, _ in sent[0]["headers"])
    assert len(recorded) == 1 and recorded[0][5] == 6  # the response bytes, not the trailing snapshot


def test_real_app_records_route_template_and_unhandled_errors():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/items/{item_id}")
    def item(item_id: str):
        return {"id": item_id}

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    app.add_middleware(request_timing.RequestTimingMiddleware)
    client = TestClient(app, raise_server_exceptions=False)
    assert "server-timing" in client.get("/items/secret-id").headers
    assert client.get("/boom").status_code == 500

    keys = {key[1:] for key in request_timing._aggregates}
    assert keys == {("GET", "/items/{item_id}", "2xx"), ("GET", "/boom", "5xx")}
    item = next(value for key, value in request_timing._aggregates.items() if key[2] == "/items/{item_id}")
    boom = next(value for key, value in request_timing._aggregates.items() if key[2] == "/boom")
    assert item.sum_bytes > 0 and item.max_bytes == item.sum_bytes
    assert boom.sum_bytes is None and boom.max_bytes is None


@pytest.mark.asyncio
async def test_cancelled_request_is_recorded_as_client_closed():
    """A caller that stops waiting cancels the handler; that request still counts, with its time so far."""
    started = asyncio.Event()

    async def app(scope, receive, send):
        started.set()
        await asyncio.sleep(3600)

    async def send(message):
        raise AssertionError("nothing is sent")

    task = asyncio.create_task(request_timing.RequestTimingMiddleware(app)(
        {"type": "http", "method": "GET", "route": SimpleNamespace(path="/slow")}, None, send))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert {key[1:] for key in request_timing._aggregates} == {("GET", "/slow", "4xx")}
    aggregate = next(iter(request_timing._aggregates.values()))
    assert aggregate.count == 1 and aggregate.sum_bytes is None


def test_request_over_five_seconds_is_logged_with_its_db_timing(caplog):
    """The analytics row is unreadable outside the state root, so a request over 5 s is also a log record."""
    import time

    scope = {"method": "GET", "route": SimpleNamespace(path="/api/items/{item_id}")}
    timing = request_timing.DbTiming(queue_ms=10, execution_ms=20, read_queue_ms=1, read_execution_ms=2,
                                     bulk_queue_ms=300, bulk_execution_ms=4_000)
    with caplog.at_level("WARNING", logger=request_timing.__name__):
        request_timing.RequestTimingMiddleware._record(scope, time.perf_counter() - 2, 200, timing, 10)
        request_timing.RequestTimingMiddleware._record(scope, time.perf_counter() - 6, 499, timing, None)

    assert len(request_timing._slow_requests) == 2
    [record] = [r for r in caplog.records if r.name == request_timing.__name__]
    message = record.getMessage()
    assert record.levelname == "WARNING"
    assert message.startswith("slow request GET /api/items/{item_id} status=499 dur_ms=6")
    assert ("dbq_ms=10 db_ms=20 dbq_read_ms=1 db_read_ms=2 dbq_bulk_ms=300 db_bulk_ms=4000 "
            "response_bytes=None") in message


def test_a_slow_request_logs_whether_it_was_computing_or_waiting(caplog, monkeypatch):
    """Rows and CPU are the request's own; the proc_ pair is the process's over the window."""
    import time

    from infra import proc_rusage

    monkeypatch.setattr(proc_rusage, "snapshot", lambda: (1_005, 64 * 1024))
    scope = {"method": "GET", "route": SimpleNamespace(path="/api/items/{item_id}")}
    timing = request_timing.DbTiming(queue_ms=10, execution_ms=4_000, rows_fetched=12_000,
                                     cpu_ns=1_500_000_000)

    with caplog.at_level("WARNING", logger=request_timing.__name__):
        request_timing.RequestTimingMiddleware._record(
            scope, time.perf_counter() - 6, 200, timing, 10, (1_000, 44 * 1024),
        )

    [record] = [r for r in caplog.records if r.name == request_timing.__name__]
    assert record.getMessage().endswith(
        "response_bytes=10 db_rows_fetched=12000 db_cpu_ms=1500.0 proc_pageins=5 proc_disk_read_kb=20"
    )


def test_a_slow_request_prints_no_proc_field_where_no_counter_exists(caplog, monkeypatch):
    import time

    from infra import proc_rusage

    monkeypatch.setattr(proc_rusage, "snapshot", lambda: None)
    scope = {"method": "GET", "route": SimpleNamespace(path="/api/items/{item_id}")}
    timing = request_timing.DbTiming(execution_ms=6_000, rows_fetched=3, cpu_ns=1_000_000)

    with caplog.at_level("WARNING", logger=request_timing.__name__):
        request_timing.RequestTimingMiddleware._record(
            scope, time.perf_counter() - 6, 200, timing, 10, (1, 1),
        )

    [record] = [r for r in caplog.records if r.name == request_timing.__name__]
    assert record.getMessage().endswith("db_rows_fetched=3 db_cpu_ms=1.0")
    assert "proc_pageins" not in record.getMessage()


@pytest.mark.asyncio
async def test_websocket_passthrough():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    await request_timing.RequestTimingMiddleware(app)({"type": "websocket"}, None, None)
    assert seen == ["websocket"]


@pytest.mark.asyncio
async def test_db_pool_timing_accumulates_in_request_context():
    token = request_timing._request_db_timing.set(request_timing.DbTiming())
    try:
        assert await run_in_db(lambda: "ok") == "ok"
        timing = request_timing._request_db_timing.get()
        assert timing is not None and timing.execution_ms >= 0 and timing.queue_ms >= 0
    finally:
        request_timing._request_db_timing.reset(token)


@pytest.mark.asyncio
async def test_default_executor_work_books_no_database_timing():
    """Shell, Git and filesystem work runs off the DB pool, so it reaches no db figure (#3768).

    ``run_off_db`` uses the default executor and ``run_in_db`` the DB pool, and both pass
    ``lane=None``, so the two are told apart by the executor alone.
    """
    import time

    def job():
        time.sleep(0.01)
        return "ok"

    token = request_timing._request_db_timing.set(request_timing.DbTiming())
    try:
        assert await run_off_db(job) == "ok"
        assert request_timing._request_db_timing.get() == request_timing.DbTiming()
        assert await run_in_db(job) == "ok"
        pooled = request_timing._request_db_timing.get()
        assert pooled is not None and pooled.execution_ms >= 10 and pooled.queue_ms >= 0
    finally:
        request_timing._request_db_timing.reset(token)
