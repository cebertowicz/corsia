"""The runner's own sweep with its reads in a real pool helper process.

Every scenario restores the same seeded file and compares the sweep's outcome
(enqueued triggers, deliveries, driven threads, plan wakes) with the server-only
sweep's. A helper that fails, is killed, is saturated or is cancelled must leave
the outcome identical: the server redoes the read, and nothing is applied twice.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3

import pytest

from automation import schedules
from automation.continuation import helper, runner
from infra import agent_pool

NOW = "2026-08-01T00:00:00+00:00"


@pytest.fixture
def seed(isolated_db, tmp_path):
    """A seed with a silent worker (prepare path) and a due clock (due path)."""
    from tests.child_parent_notice_helpers import begin_worker_turn, delegated, seeded_db
    import infra.database

    memory = seeded_db()
    delegated(memory)
    begin_worker_turn(memory)
    schedules.create(
        "parent", "project-1", "parent", kind="clock", spec="2026-07-31T23:00:00+00:00",
        max_runs=1, now="2026-07-31T00:00:00+00:00", db=memory,
    )
    memory.commit()
    saved = tmp_path / "seed.db"
    target = sqlite3.connect(saved)
    memory.backup(target)
    target.close()

    def restore() -> None:
        source = sqlite3.connect(saved)
        live = sqlite3.connect(infra.database.DB_PATH)
        source.backup(live)
        live.execute("PRAGMA journal_mode=WAL")
        live.close()
        source.close()
        infra.database.close_thread_db()

    restore()
    return restore


@pytest.fixture
def recorded(monkeypatch):
    """Record deliveries, driven threads and fallback warnings; start no Turn."""
    from plans import public

    seen = {"delivered": [], "driven": [], "fallback": [], "calls": []}

    async def deliver(thread_id, event, *_args, **_kwargs) -> bool:
        seen["delivered"].append((thread_id, event))
        return True

    async def drive(thread_ids, *_args, **_kwargs):
        seen["driven"].append(sorted(thread_ids))

    def warning(message, *args, **_kwargs):
        if "not a helper" in message:
            seen["fallback"].append(args)

    monkeypatch.setattr(public, "drive_threads", drive)
    monkeypatch.setattr(runner.logger, "warning", warning)
    seen["deliver"] = deliver
    return seen


@pytest.fixture
async def pool(monkeypatch):
    started = agent_pool.AgentPool(limit=1, idle_seconds=5, cancel_grace=0.05)
    real_call = started.call

    async def counting(operation, payload, **kwargs):
        if operation == "continuation.read":
            started.calls.append(payload.get("step"))
        return await real_call(operation, payload, **kwargs)

    started.calls = []
    monkeypatch.setattr(started, "call", counting)
    monkeypatch.setattr(agent_pool, "_pool", started)
    monkeypatch.setattr(helper, "_enabled", True)
    yield started
    monkeypatch.setattr(agent_pool, "_pool", None)
    await started.close()


def _outcome(recorded) -> dict:
    import infra.database

    db = sqlite3.connect(infra.database.DB_PATH)

    def same(value):
        return re.sub(r"\d{4}-\d\d-\d\d[T ][\d:.]+(?:[+-]\d\d:\d\d|Z)?", "TIME", str(value))

    triggers = sorted(tuple(r) for r in db.execute(
        "SELECT kind, thread_id, subject_id, dedupe_key, state, reason FROM continuation_triggers"))
    wakes = sorted(same(r[0]) for r in db.execute("SELECT id FROM messages WHERE id LIKE 'plan-wake:%'"))
    db.close()
    return {
        "triggers": triggers, "wakes": wakes,
        "delivered": list(recorded["delivered"]), "driven": list(recorded["driven"]),
    }


async def _sweeps(recorded, count: int = 1) -> dict:
    for _ in range(count):
        await runner.sweep(NOW, deliver=recorded["deliver"])
    return _outcome(recorded)


def _reset(recorded) -> None:
    for key in ("delivered", "driven", "fallback"):
        recorded[key].clear()


async def _server_only(seed, recorded, monkeypatch, count: int = 1) -> dict:
    with monkeypatch.context() as patch:
        patch.setattr(agent_pool, "_pool", None)
        result = await _sweeps(recorded, count)
    seed()
    _reset(recorded)
    return result


@pytest.mark.asyncio
async def test_helper_sweep_equals_the_server_sweep_and_repeats_nothing(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch, count=2)
    assert expected["wakes"] and expected["triggers"], "seed produced no wake"
    assert await _sweeps(recorded, count=2) == expected
    assert recorded["fallback"] == []
    # Each sweep: four prepare reads and one due read, all in the helper.
    assert pool.calls == ["prepare"] * 4 + ["due"] + ["prepare"] * 4 + ["due"]


@pytest.mark.asyncio
async def test_no_running_pool_runs_in_the_server_without_a_warning(seed, recorded, monkeypatch):
    monkeypatch.setattr(agent_pool, "_pool", None)
    assert not helper.available()
    assert (await _sweeps(recorded))["wakes"]
    assert recorded["fallback"] == []


@pytest.mark.asyncio
async def test_startup_starts_the_pool_history_search_shares_without_a_child(monkeypatch):
    from infra.db_async import _bulk_pool

    monkeypatch.setattr(agent_pool, "_pool", None)
    monkeypatch.setattr(agent_pool, "_shutdown", False)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    helper.configure()
    started = agent_pool._pool
    try:
        assert helper._enabled and helper.available()
        assert started.limit == 2 and started._workers == {}
        # History search's own start expression returns this pool and cannot raise.
        assert agent_pool.start(limit=min(_bulk_pool._max_workers, agent_pool.core_ceiling())) is started
    finally:
        await started.close()


@pytest.mark.asyncio
async def test_one_slot_keeps_the_sweep_on_the_server_even_after_search_starts_a_pool(seed, recorded, monkeypatch):
    monkeypatch.setattr(agent_pool, "_pool", None)
    monkeypatch.setattr(agent_pool, "_shutdown", False)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 1)
    helper.configure()
    assert not helper._enabled and agent_pool._pool is None
    searched = agent_pool.start(limit=1)
    calls = []
    real_call = searched.call

    async def counting(operation, payload, **kwargs):
        calls.append(operation)
        return await real_call(operation, payload, **kwargs)

    monkeypatch.setattr(searched, "call", counting)
    try:
        assert not helper.available()
        assert (await _sweeps(recorded))["wakes"]
        assert calls == [] and recorded["fallback"] == []
    finally:
        await searched.close()


def _kill(pool) -> None:
    for worker in list(pool._workers.values()):
        if worker.proc.returncode is None:
            worker.proc.kill()


@pytest.mark.asyncio
async def test_worker_killed_before_the_sweep(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch)
    await pool.call("fixture.echo", "warm", agent_id="a", thread_id="t", queue_timeout=10, execution_timeout=30)
    _kill(pool)
    assert await _sweeps(recorded) == expected


@pytest.mark.asyncio
async def test_worker_killed_during_its_read_falls_back_once(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch)
    counting = pool.call

    async def slow(operation, payload, **kwargs):
        if operation == "continuation.read" and payload.get("kind") == "silent_child":
            payload = {**payload, "_test_delay": 5}
            asyncio.get_running_loop().call_later(1.0, _kill, pool)
        return await counting(operation, payload, **kwargs)

    monkeypatch.setattr(pool, "call", slow)
    assert await _sweeps(recorded) == expected
    assert len(recorded["fallback"]) == 1
    assert "WorkerFailed" in str(recorded["fallback"][0])


@pytest.mark.asyncio
async def test_worker_killed_after_returning_its_read(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch, count=2)
    counting = pool.call

    async def then_kill(operation, payload, **kwargs):
        result = await counting(operation, payload, **kwargs)
        _kill(pool)
        return result

    monkeypatch.setattr(pool, "call", then_kill)
    # The returned read is applied once. The next call may still be handed the dead
    # worker before its exit is reaped; that call fails and the server reads instead.
    assert await _sweeps(recorded, count=2) == expected
    assert all("WorkerFailed" in str(args) for args in recorded["fallback"])


@pytest.mark.asyncio
async def test_saturated_pool_holds_the_sweep_like_the_server_and_then_uses_the_helper(
        seed, recorded, pool, monkeypatch):
    # The server's reads have no deadline today, so a busy helper is waited for, not timed out.
    expected = await _server_only(seed, recorded, monkeypatch)
    busy = asyncio.create_task(pool.call(
        "fixture.echo", {"_test_delay": 1}, agent_id="a", thread_id="t", queue_timeout=10, execution_timeout=30,
    ))
    while not pool._workers:
        await asyncio.sleep(0.05)
    assert await _sweeps(recorded) == expected
    assert busy.done() and await busy == {"_test_delay": 1}
    assert recorded["fallback"] == []
    assert "due" in pool.calls


@pytest.mark.asyncio
async def test_a_bounded_queue_that_runs_out_reads_in_the_server(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch)
    monkeypatch.setattr(helper, "QUEUE_TIMEOUT_SECONDS", 0.3)
    busy = asyncio.create_task(pool.call(
        "fixture.echo", {"_test_delay": 4}, agent_id="a", thread_id="t", queue_timeout=10, execution_timeout=30,
    ))
    while not pool._workers:
        await asyncio.sleep(0.05)
    assert await _sweeps(recorded) == expected
    assert len(recorded["fallback"]) == 1 and "TimeoutError" in str(recorded["fallback"][0])
    assert pool.calls == ["prepare"]  # one timed-out wait, then the server for the rest of the sweep
    assert await busy == {"_test_delay": 4}


@pytest.mark.asyncio
async def test_restart_mid_sweep_then_a_new_sweep_neither_drops_nor_repeats(seed, recorded, pool, monkeypatch):
    expected = await _server_only(seed, recorded, monkeypatch)
    counting = pool.call
    entered = asyncio.Event()

    async def hang(operation, payload, **kwargs):
        if operation == "continuation.read" and payload.get("step") == "due":
            entered.set()
            payload = {**payload, "_test_delay": 30}
        return await counting(operation, payload, **kwargs)

    monkeypatch.setattr(pool, "call", hang)
    interrupted = asyncio.create_task(runner.sweep(NOW, deliver=recorded["deliver"]))
    await entered.wait()
    interrupted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await interrupted
    monkeypatch.setattr(pool, "call", counting)
    # The interrupted sweep applied its prepare writes; the new one must not repeat them.
    assert (await _sweeps(recorded))["wakes"] == expected["wakes"]
    assert _outcome(recorded)["triggers"] == expected["triggers"]
    assert sorted(recorded["delivered"]) == sorted(expected["delivered"])


@pytest.mark.asyncio
async def test_progress_between_the_helper_read_and_the_write_cancels_the_wake(seed, recorded, pool, monkeypatch):
    """The server's write re-reads the helper's candidates, so a worker that moved is not woken."""
    import infra.database

    real = helper.prepare_read

    async def then_progress(kind, now):
        value, error = await real(kind, now)
        if kind == "silent_child":
            assert value == ["turn-1"]
            db = sqlite3.connect(infra.database.DB_PATH)
            db.execute("UPDATE active_turns SET started_at='2026-07-31T23:59:00' WHERE id='turn-1'")
            db.commit()
            db.close()
        return value, error

    monkeypatch.setattr(helper, "prepare_read", then_progress)
    outcome = await _sweeps(recorded)
    assert not [w for w in outcome["wakes"] if "child_silent" in w]
    assert recorded["fallback"] == []
