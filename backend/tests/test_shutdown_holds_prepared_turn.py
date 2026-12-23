"""A Turn still preparing when a shutdown begins sends nothing until the next startup (#4676).

Each test claims a real Turn, holds it in preparation, stops as the lifespan does (see
``_begin_stop``) and lets the preparation finish on its own: nothing cancels it. The drain and
the startup recovery that follow are real. The provider dispatch is a recorder, except in the
rule worker's test, which runs the Claude Code runtime over a fake ``claude``.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from loguru import logger

from infra.background_tasks import drain
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401
from tests.rule_worker_helpers import make_rule, owner_wakes, request, starts, world  # noqa: F401
from tests.test_shutdown_keeps_claimed_input import (  # noqa: F401
    THREAD, _inputs, _next_startup, _prepared, _queue, _running_turn, _state, thread,
)


def _hold_preparation(monkeypatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold each Turn's preparation before its body runs: (it got there, let it go on)."""
    from infra import thread_execution

    prepare = thread_execution._prepare_batch
    reached, release = asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        reached.set()
        await release.wait()
        return await prepare(*args, **kwargs)

    monkeypatch.setattr(thread_execution, "_prepare_batch", held)
    return reached, release


def _record_sends(monkeypatch, row: dict) -> list[str]:
    """Every message id that reaches the provider seam, in order; each send is accepted."""
    from infra import thread_execution

    _prepared(monkeypatch, row, "claude-code")
    prepare = thread_execution._prepare_batch
    sent: list[str] = []

    async def prepare_ids(batch, **kwargs):
        return replace(await prepare(batch, **kwargs), content=[item.message_id for item in batch.items])

    async def dispatch(_provider, context):
        sent.extend(context.content)
        await context.settle_delivery()
        return "recorder", None, context.preadmitted_turn

    monkeypatch.setattr(thread_execution, "_prepare_batch", prepare_ids)
    monkeypatch.setattr("infra.send_dispatch.dispatch", dispatch)
    return sent


async def _begin_stop() -> None:
    """The lifespan's steps up to the drain: the signal, the loop, Native, Claude Code."""
    import infra.app_loop as app_loop
    from app_shutdown_native import shutdown_native_turns
    from subagents.cc_shutdown import shutdown_all

    app_loop.capture(asyncio.get_running_loop())
    app_loop.begin_shutdown()
    app_loop.clear()
    await shutdown_native_turns(logger)
    await shutdown_all()


async def _restart_and_drive() -> None:
    """Recover as the next startup does, then drive every Turn it claimed to its end."""
    from core.turn_core import persist_turn_settlement
    from infra.thread_execution import drive_claimed_batch

    recovered = _next_startup()
    waiting = [s.successor for s in recovered.settlements if s.successor is not None]
    waiting.extend(recovered.batches)
    while waiting:
        batch = waiting.pop(0)
        await drive_claimed_batch(batch)
        settled = persist_turn_settlement(batch.turn_id, "completed")
        if settled.successor is not None:
            waiting.append(settled.successor)


def _script_wakes_its_owner() -> asyncio.Task:
    """The Turn a finished script starts for its owner."""
    from automation import script_runner

    _queue("held")
    script_runner._start("run", script_runner._drive_owner(THREAD))
    return script_runner._in_flight["run"]


def _next_turn_after_one_ends() -> asyncio.Task:
    """The Turn Claude Code starts for the input that waited behind a finished one."""
    from core.turn_core import BOOT_EPOCH, persist_turn_settlement
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_inputs import start_idle_turn
    from subagents.cc_stream_control import start_terminal_driver

    _queue("finished")
    first = start_idle_turn(THREAD, turn_id="finished-turn", boot_epoch=BOOT_EPOCH, started_at="t1")
    begin_batch_write(first, attempt_id="attempt-1", started_at="t1")
    settle_batch_write("attempt-1", outcome="accepted")
    _queue("held", seq=2)
    session = SimpleNamespace(corsia_thread_id=THREAD, _proc=None, _terminal_driver=None)
    return start_terminal_driver(session, persist_turn_settlement("finished-turn", "completed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["before-drain", "after-drain"])
@pytest.mark.parametrize("start", [_script_wakes_its_owner, _next_turn_after_one_ends])
async def test_a_turn_still_preparing_at_the_stop_is_sent_once_and_in_its_place_after_the_restart(
    thread, drained, monkeypatch, start, ends,  # noqa: F811
):
    from automation import script_runner

    monkeypatch.setattr(script_runner.sweep_wake, "sweep_soon", lambda: None)
    sent = _record_sends(monkeypatch, thread)
    reached, release = _hold_preparation(monkeypatch)
    task = start()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    held_by = _running_turn()
    _queue("behind", seq=3)

    await _begin_stop()
    if ends == "after-drain":
        await drain()
    release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), _HANG_GUARD_SECONDS)
    await drain()

    assert sent == []
    assert _inputs()[-2:] == [("held", "queued", held_by), ("behind", "queued", None)]
    assert task.exception() is None

    await _restart_and_drive()
    assert sent == ["held", "behind"]
    assert [state for _id, state, _turn in _inputs()[-2:]] == ["delivered", "delivered"]


@pytest.mark.asyncio
async def test_a_persons_stop_on_that_turn_still_ends_it(thread, drained, monkeypatch):  # noqa: F811
    import infra.app_loop as app_loop
    from infra.thread_execution import drive_thread
    from ws.stop_control import _stop_exact_turn

    sent = _record_sends(monkeypatch, thread)
    reached, release = _hold_preparation(monkeypatch)
    _queue()
    task = asyncio.create_task(drive_thread(THREAD))
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    app_loop.capture(asyncio.get_running_loop())
    app_loop.begin_shutdown()

    receipt = await _stop_exact_turn({"id": "user-1"}, THREAD, None, None, _running_turn(), log=logger)
    release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), _HANG_GUARD_SECONDS)
    await drain()

    assert receipt.outcome == "stopped"
    assert _state() == (("cancelled", "proved_no_write", True), ["cancelled"])
    await _restart_and_drive()
    assert sent == []


@pytest.mark.asyncio
async def test_an_http_sender_of_that_turn_is_told_its_message_is_queued(
    thread, drained, monkeypatch,  # noqa: F811
):
    import api.delegation as delegation
    import infra.app_loop as app_loop

    async def signed_in(_token):
        return {"id": "user-1"}

    monkeypatch.setattr(delegation, "authenticate_async", signed_in)
    sent = _record_sends(monkeypatch, thread)
    reached, release = _hold_preparation(monkeypatch)
    app = FastAPI()
    app.include_router(delegation.router)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        asking = asyncio.create_task(client.post(
            f"/api/delegation/threads/{THREAD}/send", params={"token": "t"},
            json={"message": "hello", "from_thread_id": THREAD},
        ))
        await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
        app_loop.capture(asyncio.get_running_loop())
        app_loop.begin_shutdown()
        release.set()
        answer = await asyncio.wait_for(asking, _HANG_GUARD_SECONDS)

    assert sent == []
    assert (answer.status_code, answer.json()["status"]) == (200, "queued")
    message_id = answer.json()["queued"]["message_id"]
    assert _inputs()[-1][:2] == (message_id, "queued")
    await _restart_and_drive()
    assert sent.count(message_id) == 1


@pytest.mark.asyncio
async def test_a_rule_workers_first_turn_starts_no_second_process_and_runs_after_the_restart(
    world, drained, monkeypatch,  # noqa: F811
):
    import infra.app_loop as app_loop
    from automation import worker_runner
    from infra.thread_execution import drive_claimed_batch
    from infra.thread_recovery import recover_threads
    from subagents.cc_runtime_state import _LIVE

    monkeypatch.setattr(worker_runner, "poke", lambda **_kwargs: None)
    launches = world["reply"].with_name("reply.launches")
    reached, release = _hold_preparation(monkeypatch)
    rule = await make_rule()
    await request()
    task = asyncio.create_task(worker_runner._passes())
    await asyncio.wait_for(reached.wait(), 60)  # Longer: this wait covers a whole worker spawn.
    worker = starts(rule)[0][3]
    # The spawn starts the worker's process before its first turn is prepared, and the stop ends it.
    # Wait until that launch is on record, so the counts below see only what the stop lets through.
    async with asyncio.timeout(_HANG_GUARD_SECONDS):
        while not launches.exists() or not launches.read_text().endswith("\n"):
            await asyncio.sleep(0.01)

    await _begin_stop()
    release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), _HANG_GUARD_SECONDS)
    await drain()
    assert _LIVE.get(worker) is None and len(launches.read_text().splitlines()) == 1
    assert starts(rule)[0][:2] == ("started", None)

    app_loop.capture(asyncio.get_running_loop())
    recovered = recover_threads(
        boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: str(uuid.uuid4()),
    )
    (batch,) = [s.successor for s in recovered.settlements
                if s.successor is not None and s.successor.thread_id == worker]
    await drive_claimed_batch(batch)
    for _ in range(300):
        await worker_runner.drive()
        if starts(rule)[0][0] != "started":
            break
        await asyncio.sleep(0.05)
    assert starts(rule)[0][:2] == ("returned", None)
    assert len(launches.read_text().splitlines()) == 2
    assert owner_wakes() == []
