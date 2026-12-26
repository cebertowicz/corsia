"""A cancelled request keeps the figures of the database job it was waiting for."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from infra import db_async, request_timing
from infra.database import get_db
from infra.db_async import run_bulk, run_in_db, run_off_db, run_read

# A hang guard, not a timing assertion.
_WAIT_SECONDS = 30
_LANES = {None: run_in_db, "read": run_read, "bulk": run_bulk}


@pytest.fixture
def recorded(monkeypatch):
    """Every job recorded, as (queue seconds, run seconds, lane, rows, CPU ns)."""
    calls: list[tuple] = []
    real = request_timing.add_db_timing

    def record(*figures):
        calls.append(figures)
        real(*figures)

    monkeypatch.setattr(request_timing, "add_db_timing", record)
    return calls


class _Job:
    """A job that reads three rows, uses some CPU, then holds its worker until released."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.started, self.release, self.finished = threading.Event(), threading.Event(), threading.Event()
        self.error = error

    def __call__(self) -> str:
        db = get_db()
        try:
            db.execute("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3").fetchall()
        finally:
            db.close()
        until = time.thread_time() + 0.02
        while time.thread_time() < until:
            pass
        self.started.set()
        self.release.wait(_WAIT_SECONDS)
        self.finished.set()
        if self.error is not None:
            raise self.error
        return "completed"

    async def wait_started(self) -> None:
        assert await asyncio.to_thread(self.started.wait, _WAIT_SECONDS)


async def _cancel_while_running(run, job: _Job) -> None:
    """Cancel the caller once its job has started, let the job end, and see the cancellation arrive."""
    task = asyncio.create_task(run(job))
    try:
        await job.wait_started()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        job.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        job.release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert job.finished.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["returned", "failed"])
@pytest.mark.parametrize("lane", list(_LANES), ids=["default", "read", "bulk"])
async def test_a_cancelled_callers_job_is_recorded_once_with_all_its_figures(isolated_db, recorded, lane, fails):
    await _cancel_while_running(_LANES[lane], _Job(LookupError("worker failed") if fails else None))

    [(queue, ran, seen_lane, rows, cpu_ns)] = recorded
    assert queue >= 0 and seen_lane == lane and rows == 3
    assert cpu_ns >= 20_000_000 and ran >= 0.02


@pytest.mark.asyncio
async def test_a_job_that_finished_as_its_caller_was_cancelled_is_recorded_once(isolated_db, recorded):
    job = _Job()
    job.release.set()
    task = asyncio.create_task(run_read(job))
    await asyncio.sleep(0)  # the job is submitted
    # Hold the loop until the worker has handed back its result, so both are waiting for the caller at once.
    assert job.finished.wait(_WAIT_SECONDS)
    db_async._read_pool.submit(lambda: None).result(_WAIT_SECONDS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert [(lane, rows) for _, _, lane, rows, _ in recorded] == [("read", 3)]


@pytest.mark.asyncio
async def test_a_job_that_itself_raised_a_cancellation_is_recorded_once(isolated_db, recorded):
    job = _Job(asyncio.CancelledError("raised by the job"))
    job.release.set()
    with pytest.raises(asyncio.CancelledError):
        await run_read(job)

    assert [(lane, rows) for _, _, lane, rows, _ in recorded] == [("read", 3)]


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["read", "bulk"])
async def test_a_withdrawn_job_records_the_wait_it_had_and_nothing_else(isolated_db, recorded, lane):
    run, pool = _LANES[lane], getattr(db_async, f"_{lane}_pool")
    holders = [_Job() for _ in range(pool._max_workers)]
    held = [asyncio.create_task(run(job)) for job in holders]
    ran = threading.Event()
    try:
        for job in holders:
            await job.wait_started()
        queued = asyncio.create_task(run(ran.set))
        await asyncio.sleep(0.05)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(queued, _WAIT_SECONDS)

        [(queue, *rest)] = recorded  # the holders are still running
        assert queue >= 0.04 and rest == [0.0, lane, 0, 0]
    finally:
        for job in holders:
            job.release.set()
        await asyncio.gather(*held, return_exceptions=True)
    assert not ran.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", list(_LANES), ids=["default", "read", "bulk"])
async def test_a_failure_to_record_never_replaces_the_cancellation(isolated_db, monkeypatch, lane):
    def broken(*_figures):
        raise RuntimeError("the recorder is broken")

    monkeypatch.setattr(request_timing, "add_db_timing", broken)

    await _cancel_while_running(_LANES[lane], _Job())  # sees CancelledError, with the worker joined first


@pytest.mark.asyncio
async def test_a_cancelled_job_outside_the_database_is_not_recorded(isolated_db, recorded):
    await _cancel_while_running(run_off_db, _Job())

    assert recorded == []


@pytest.mark.asyncio
async def test_a_cancelled_requests_log_line_carries_its_jobs_figures(isolated_db, monkeypatch, caplog):
    monkeypatch.setattr(request_timing, "_LOGGED_SLOW_MS", 0)
    job = _Job()

    async def app(scope, receive, send):
        await run_bulk(job)

    async def request(target) -> None:
        scope = {"type": "http", "method": "GET", "route": SimpleNamespace(path="/slow")}
        await request_timing.RequestTimingMiddleware(app)(scope, None, None)

    with caplog.at_level("WARNING", logger=request_timing.__name__):
        await _cancel_while_running(request, job)

    [message] = [r.getMessage() for r in caplog.records if r.name == request_timing.__name__]
    figures = dict(part.split("=", 1) for part in message.split() if "=" in part)
    assert figures["status"] == "499" and figures["db_rows_fetched"] == "3"
    assert float(figures["db_bulk_ms"]) >= 20 and float(figures["db_cpu_ms"]) >= 20
