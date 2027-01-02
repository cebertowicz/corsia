"""Pool cleanup retains capacity and recovers from failed reaping."""
import asyncio
import logging
import signal
import sys
import time

import pytest

from infra import agent_pool, worker_wait_timing


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="Unix signals required")
async def test_shutdown_kills_term_ignoring_child():
    pool = agent_pool.AgentPool(limit=1, cancel_grace=0.1)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c",
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    pool._register(proc)
    try:
        assert await asyncio.wait_for(proc.stdout.readline(), 3) == b"ready\n"
        started = time.monotonic()
        await asyncio.wait_for(pool.close(), 2)
        assert proc.returncode == -signal.SIGKILL
        assert time.monotonic() - started < pool.cancel_grace + 1
        assert not pool._workers
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@pytest.mark.asyncio
async def test_cancel_signals_child_before_cancelling_io():
    from types import SimpleNamespace

    pool = agent_pool.AgentPool(limit=1)
    events = []
    ready = asyncio.Event()
    proc = SimpleNamespace(returncode=None, terminate=lambda: events.append("term"))
    worker = SimpleNamespace(proc=proc, io=None)

    async def operation():
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("io cancelled")

    task = asyncio.create_task(pool._run_io(worker, operation()))
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["term", "io cancelled"]


@pytest.mark.asyncio
async def test_idle_reap_failure_retains_capacity_and_shutdown_retries(monkeypatch, caplog):
    pool = agent_pool.AgentPool(limit=1, idle_seconds=0.02)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", lambda *_: None)
    original = pool._reap
    failed = asyncio.Event()
    attempts = 0

    async def reap(worker):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            failed.set()
            raise RuntimeError("reap failed")
        await original(worker)

    monkeypatch.setattr(pool, "_reap", reap)
    try:
        with caplog.at_level(logging.ERROR, logger=agent_pool.__name__):
            assert await pool.call("fixture.echo", "ok", agent_id="a", thread_id="t",
                                   queue_timeout=1, execution_timeout=1) == "ok"
            worker = next(iter(pool._workers.values()))
            await asyncio.wait_for(failed.wait(), 1)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert worker.state is agent_pool.WorkerState.REAP_FAILED
            with pytest.raises(asyncio.TimeoutError):
                await pool.call("fixture.echo", "next", agent_id="a", thread_id="t",
                                queue_timeout=0.03, execution_timeout=1)
            assert "Worker reap failed: RuntimeError" in caplog.text
        await pool.close()
        assert attempts == 2
        assert worker.proc.returncode is not None
        assert not pool._workers
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_idle_reap_failure_is_reported_once(monkeypatch, caplog):
    pool = agent_pool.AgentPool(limit=1, idle_seconds=0.02)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", lambda *_: None)
    original = pool._reap
    failed = asyncio.Event()

    async def fail_once(worker):
        monkeypatch.setattr(pool, "_reap", original)
        failed.set()
        raise RuntimeError("reap failed")

    monkeypatch.setattr(pool, "_reap", fail_once)
    try:
        with caplog.at_level(logging.ERROR, logger=agent_pool.__name__):
            await pool.call("fixture.echo", "ok", agent_id="a", thread_id="t",
                            queue_timeout=1, execution_timeout=1)
            await asyncio.wait_for(failed.wait(), 1)
            await asyncio.sleep(.01)
            assert len([r for r in caplog.records if "failed" in r.message.lower()]) == 1
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_awaited_reap_failure_is_reported_once_and_retained(monkeypatch, caplog):
    pool = agent_pool.AgentPool(limit=1, idle_seconds=10)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", lambda *_: None)
    await pool.call("fixture.echo", "ok", agent_id="a", thread_id="t",
                    queue_timeout=1, execution_timeout=1)
    original = pool._reap
    failed = asyncio.Event()

    async def fail_once(worker):
        monkeypatch.setattr(pool, "_reap", original)
        failed.set()
        raise RuntimeError("reap failed")

    monkeypatch.setattr(pool, "_reap", fail_once)
    try:
        with caplog.at_level(logging.ERROR, logger=agent_pool.__name__):
            call = asyncio.create_task(pool.call("fixture.echo", {"_test_delay": 10},
                                                 agent_id="a", thread_id="t",
                                                 queue_timeout=1, execution_timeout=20))
            await asyncio.sleep(.05)
            call.cancel()
            with pytest.raises(RuntimeError, match="reap failed"):
                await call
            await asyncio.wait_for(failed.wait(), 1)
            assert len(pool._workers) == 1
            assert len([r for r in caplog.records if "failed" in r.message.lower()]) == 1
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_cancelled_reap_waiter_does_not_cancel_cleanup(monkeypatch):
    pool = agent_pool.AgentPool(limit=1, idle_seconds=10)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", lambda *_: None)
    await pool.call("fixture.echo", "ok", agent_id="a", thread_id="t",
                    queue_timeout=1, execution_timeout=1)
    worker = next(iter(pool._workers.values()))
    worker.timer.cancel()
    entered, release = asyncio.Event(), asyncio.Event()
    original = pool._reap

    async def delayed(worker):
        entered.set()
        await release.wait()
        await original(worker)

    monkeypatch.setattr(pool, "_reap", delayed)
    waiter = asyncio.create_task(pool._discard(worker))
    await entered.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert worker.state is agent_pool.WorkerState.REAPING
    release.set()
    await pool.close()
    assert worker.proc.returncode is not None
    assert not pool._workers
