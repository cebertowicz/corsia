"""The application owns and reaps its worker pool through lifespan teardown."""

import asyncio

import pytest
from fastapi import FastAPI

import app_lifecycle
from infra import agent_pool, search_pool_route
from tests.test_app_lifecycle_shutdown import _isolate_lifespan


@pytest.fixture(autouse=True)
def restore_search_route(monkeypatch):
    monkeypatch.setattr(search_pool_route, "_use_pool", search_pool_route._use_pool)


@pytest.mark.asyncio
async def test_untouched_lifespan_does_not_start_pool_or_wait_flusher(monkeypatch):
    _isolate_lifespan(monkeypatch)
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("untouched lifespan spawned a child")
    monkeypatch.setattr(agent_pool.asyncio, "create_subprocess_exec", unexpected_spawn)
    assert agent_pool._pool is None
    assert not any(t.get_name() == "worker-wait-timing-flush" for t in asyncio.all_tasks())
    async with app_lifecycle.lifespan(FastAPI()):
        assert agent_pool._pool is None
        assert not any(t.get_name() == "worker-wait-timing-flush" for t in asyncio.all_tasks())
    assert agent_pool._pool is None
    assert not any(t.get_name() == "worker-wait-timing-flush" for t in asyncio.all_tasks())


@pytest.mark.asyncio
async def test_shutdown_without_pool_is_a_noop(monkeypatch):
    assert agent_pool._pool is None
    def unexpected_pool():
        pytest.fail("shutdown constructed a pool")
    monkeypatch.setattr(agent_pool, "AgentPool", unexpected_pool)
    await agent_pool.shutdown()
    assert agent_pool._pool is None


@pytest.mark.asyncio
async def test_start_then_shutdown_without_call_spawns_nothing(monkeypatch):
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("unused pool spawned a child")
    monkeypatch.setattr(agent_pool.asyncio, "create_subprocess_exec", unexpected_spawn)
    assert agent_pool._pool is None
    pool = agent_pool.start()
    assert not pool._workers and not pool._pending_cleanup
    await agent_pool.shutdown()
    assert agent_pool._pool is None
    assert not pool._workers and not pool._pending_cleanup


@pytest.mark.asyncio
async def test_lifespan_reaps_an_assigned_worker(monkeypatch):
    _isolate_lifespan(monkeypatch)
    async with app_lifecycle.lifespan(FastAPI()):
        pool = agent_pool.start()
        result = await pool.call(
            "fixture.echo", {"value": 7}, agent_id="test", thread_id="test",
            queue_timeout=10, execution_timeout=10,
        )
        assert result == {"value": 7}
        worker, = pool._workers
        assert worker.returncode is None
    assert worker.returncode is not None
    assert not pool._workers
