"""Cancellation of the real SearchHistory subprocess and its queue."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from infra import agent_pool, search_pool_route, update_status
from tools.query_search import SearchHistoryTool


async def wait_until(predicate):
    async with asyncio.timeout(10):
        while not predicate():
            await asyncio.sleep(.01)


@pytest.fixture
def pool_route(isolated_db, tmp_path, monkeypatch):
    assert Path(isolated_db).is_absolute() and Path(isolated_db).is_relative_to(tmp_path)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    monkeypatch.setattr(agent_pool, "_shutdown", False)
    monkeypatch.setattr(search_pool_route, "_use_pool", True)
    marker = tmp_path / "child"
    original_environment = agent_pool._environment

    def environment():
        return {**original_environment(), "CORSIA_SEARCH_TEST_MARKER": str(marker)}

    monkeypatch.setattr(agent_pool, "_environment", environment)
    return marker


@pytest.mark.asyncio
async def test_started_search_is_reaped_before_cancel_returns_and_status_progresses(pool_route, monkeypatch):
    from api.system_admin import system_update_status

    monkeypatch.setattr(update_status, "update_status", lambda _: SimpleNamespace(to_dict=lambda: {"available": False}))
    task = asyncio.create_task(SearchHistoryTool().execute("missing"))
    try:
        started = pool_route.with_suffix(".started")
        await wait_until(started.exists)
        pid = int(started.read_text())
        worker = next(w for w in agent_pool.start(limit=2)._workers.values() if w.proc.pid == pid)
        status = await asyncio.wait_for(system_update_status(user={}), 3)
        assert status["available"] is False
        task.cancel()
        # TERM is immediate; allow its TERM-to-KILL grace plus 3 s for scheduling and reaping.
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, agent_pool.CANCEL_GRACE_SECONDS + 3)
        assert worker.proc.returncode is not None
        assert not pool_route.with_suffix(".finished").exists()
    finally:
        await asyncio.gather(task, return_exceptions=True)
        await agent_pool.shutdown()


@pytest.mark.asyncio
async def test_queued_search_is_withdrawn(pool_route, monkeypatch):
    pool = agent_pool.start(limit=2)
    holders = [asyncio.create_task(pool.call("fixture.echo", {"_test_delay": 4}, agent_id="a", thread_id=str(i), queue_timeout=5, execution_timeout=10)) for i in range(2)]
    search = None
    try:
        await wait_until(lambda: len(pool._workers) == 2 and all(w.io is not None and w.state is agent_pool.WorkerState.BUSY for w in pool._workers.values()))
        entered = asyncio.Event()
        acquire = pool._acquire

        async def observed_acquire(**kwargs):
            entered.set()
            return await acquire(**kwargs)

        monkeypatch.setattr(pool, "_acquire", observed_acquire)
        search = asyncio.create_task(SearchHistoryTool().execute("missing"))
        await asyncio.wait_for(entered.wait(), 3)
        assert not search.done()
        search.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(search, 3)
        for holder in holders:
            holder.cancel()
        await asyncio.gather(*holders, return_exceptions=True)
        await asyncio.wait_for(pool.call("fixture.echo", {}, agent_id="a", thread_id="barrier", queue_timeout=5, execution_timeout=5), 10)
        assert not pool_route.with_suffix(".started").exists()
    finally:
        for holder in holders:
            holder.cancel()
        await asyncio.gather(*holders, return_exceptions=True)
        if search:
            await asyncio.gather(search, return_exceptions=True)
        await agent_pool.shutdown()
