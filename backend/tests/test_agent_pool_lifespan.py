"""The application owns and reaps its worker pool through lifespan teardown."""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI

import app_lifecycle
from infra import agent_pool, agent_pool_route, search_pool_route
from tests.test_app_lifecycle_shutdown import _isolate_lifespan


@pytest.fixture(autouse=True)
def restore_search_route(monkeypatch):
    monkeypatch.setattr(search_pool_route, "_use_pool", search_pool_route._use_pool)
    monkeypatch.setattr(agent_pool_route, "_use_pool", agent_pool_route._use_pool)
    monkeypatch.setattr(agent_pool, "_shutdown", False)


def _pool_isolation(pytestconfig):
    conftest_path = str(Path(__file__).resolve().parents[1] / "conftest.py")
    conftest = pytestconfig.pluginmanager.get_plugin(conftest_path)
    return conftest._isolate_agent_pool.__wrapped__()


def test_test_pool_isolation_does_not_run_loop_when_pool_unused(monkeypatch, pytestconfig):
    def unexpected_loop(*args, **kwargs):
        pytest.fail("unused pool isolation entered an event loop")

    monkeypatch.setattr(asyncio, "run", unexpected_loop)
    fixture = _pool_isolation(pytestconfig)
    with monkeypatch.context() as clock:
        clock.setattr(agent_pool.time, "monotonic", unexpected_loop)
        next(fixture)
        with pytest.raises(StopIteration):
            next(fixture)


def test_test_pool_isolation_reaps_on_owner_loop(pytestconfig):
    loop = asyncio.new_event_loop()
    fixture = _pool_isolation(pytestconfig)
    next(fixture)
    async def create_worker():
        pool = agent_pool.start()
        await pool.call("fixture.echo", 7, agent_id="test", thread_id="test",
                        queue_timeout=10, execution_timeout=10)
        return pool, next(iter(pool._workers))
    try:
        pool, worker = loop.run_until_complete(create_worker())
        with pytest.raises(StopIteration):
            next(fixture)
        assert worker.returncode is not None
        assert not pool._workers
        assert agent_pool._pool is None
    finally:
        loop.close()


def test_test_pool_isolation_reaps_before_owner_loop_closes(pytestconfig):
    loop = asyncio.new_event_loop()
    fixture = _pool_isolation(pytestconfig)
    next(fixture)

    async def create_worker():
        pool = agent_pool.start()
        await pool.call("fixture.echo", 7, agent_id="test", thread_id="test",
                        queue_timeout=10, execution_timeout=10)
        return next(iter(pool._workers))

    worker = loop.run_until_complete(create_worker())
    loop.close()
    assert worker.returncode is not None
    assert agent_pool._pool is None
    with pytest.raises(StopIteration):
        next(fixture)


@pytest.mark.asyncio
async def test_untouched_lifespan_does_not_start_pool(monkeypatch):
    _isolate_lifespan(monkeypatch)
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("untouched lifespan spawned a child")
    monkeypatch.setattr(agent_pool.asyncio, "create_subprocess_exec", unexpected_spawn)
    assert agent_pool._pool is None
    async with app_lifecycle.lifespan(FastAPI()):
        assert agent_pool._pool is None
    assert agent_pool._pool is None


@pytest.mark.asyncio
async def test_shutdown_without_pool_is_a_noop(monkeypatch):
    assert agent_pool._pool is None
    def unexpected_pool():
        pytest.fail("shutdown constructed a pool")
    monkeypatch.setattr(agent_pool, "AgentPool", unexpected_pool)
    await agent_pool.shutdown()
    assert agent_pool._pool is None
    assert agent_pool.start() is None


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
