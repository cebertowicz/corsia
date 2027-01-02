"""Worker failures keep their actual cause."""
import asyncio
import os
import sys

import pytest

from infra import agent_pool, worker_wait_timing


@pytest.mark.asyncio
async def test_spawn_error_fails_assignment(monkeypatch):
    async def fail(*args, **kwargs):
        raise OSError("spawn failed")
    monkeypatch.setattr(agent_pool.asyncio, "create_subprocess_exec", fail)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", lambda *_: None)
    pool = agent_pool.AgentPool(limit=1)
    try:
        with pytest.raises(agent_pool.WorkerFailed):
            await pool.call("fixture.echo", "x", agent_id="a", thread_id="t",
                            queue_timeout=2, execution_timeout=2)
        await pool.close()
        assert not pool._workers
    finally:
        await pool.close()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Unix priority path")
async def test_killed_worker_does_not_attribute_priority_warning(monkeypatch):
    real_spawn = asyncio.create_subprocess_exec
    code = ("import os; "
            "os.nice=lambda n: (_ for _ in ()).throw(PermissionError(1, 'denied')); "
            "from infra.agent_pool_child import main; main()")
    async def spawn(*args, **kwargs):
        return await real_spawn(sys.executable, "-c", code, **kwargs)
    assigned = asyncio.Event()
    def record(seconds, outcome):
        if outcome == "assigned":
            assigned.set()
    monkeypatch.setattr(agent_pool.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(worker_wait_timing, "record_worker_wait", record)
    pool = agent_pool.AgentPool(limit=1)
    try:
        task = asyncio.create_task(pool.call("fixture.echo", {"_test_delay": 10},
                                            agent_id="a", thread_id="t",
                                            queue_timeout=2, execution_timeout=2))
        await asyncio.wait_for(assigned.wait(), 2)
        proc = next(iter(pool._workers))
        proc.kill()
        with pytest.raises(agent_pool.WorkerFailed, match="exit|signal") as failure:
            await task
        assert "denied" not in str(failure.value)
    finally:
        await pool.close()
