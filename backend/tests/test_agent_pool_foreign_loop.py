"""Pool children remain owned when a caller crosses event-loop boundaries."""
import asyncio
import os
import threading

import pytest

from infra import agent_pool


@pytest.fixture
def owner_loop():
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()
        loop.close()

    thread = threading.Thread(target=run)
    thread.start()
    assert ready.wait(2)
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=3)
    assert not thread.is_alive()


async def _make_pool():
    pool = agent_pool.AgentPool(limit=1, cancel_grace=0.1)
    await pool.call("fixture.echo", "ready", agent_id="agent", thread_id="thread", queue_timeout=2, execution_timeout=2)
    return pool, next(iter(pool._workers)).pid


async def _owned_pool(loop):
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_make_pool(), loop))


@pytest.mark.asyncio
async def test_call_from_foreign_loop_fails_immediately(owner_loop):
    pool, _ = await _owned_pool(owner_loop)
    try:
        with pytest.raises(agent_pool.PoolError, match="loop"):
            await asyncio.wait_for(pool.call("fixture.echo", "wrong loop", agent_id="a", thread_id="t", queue_timeout=2, execution_timeout=2), 2)
    finally:
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(pool.close(), owner_loop))


@pytest.mark.asyncio
async def test_close_from_foreign_loop_rejects_without_reaping(owner_loop):
    pool, pid = await _owned_pool(owner_loop)
    try:
        with pytest.raises(agent_pool.PoolError, match="loop"):
            await pool.close()
        os.kill(pid, 0)
        assert not pool._closed
    finally:
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(pool.close(), owner_loop))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
