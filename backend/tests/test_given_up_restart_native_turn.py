"""A restart that is given up leaves running native turns as they were."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tests.background_tasks_helpers import release_detached_tasks
from tests.test_native_safe_boundary import _response, _run_boundary_turn

THREAD_ID = "thread-1"
TURN_ID = "turn-given-up-restart"


@pytest.fixture
def running_turn(isolated_db, monkeypatch):
    """One durable native turn with the live handle a restart marks."""
    from core.native_turn_control import TurnCancelEvent
    from core.turn_core import TurnIdentity
    from infra import drain, state
    from infra.database import get_db
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_driver import admit_input
    from shared_send_fixtures import _insert_native_model

    monkeypatch.setattr(drain, "start_drain_projection", lambda _reason: {})
    monkeypatch.setattr(drain, "cancel_drain_projection", lambda: None)
    _insert_native_model()
    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
            "VALUES (?,'user-1','native/test','t0','t0')",
            (THREAD_ID,),
        )
        db.commit()
        admission = admit_input(
            THREAD_ID, role="user", content="initial", intent="apply_now",
            message_id="initial-message", turn_id=TURN_ID, boot_epoch="boot-1",
            admitted_at="t1", db=db,
        )
        begin_batch_write(admission.batch, attempt_id="write-1", started_at="t1", db=db)
        settle_batch_write("write-1", outcome="accepted", db=db)
        order = db.execute("SELECT turn_order FROM active_turns WHERE id=?", (TURN_ID,)).fetchone()[0]
        db.commit()
    finally:
        db.close()

    async def start():
        handle = TurnCancelEvent()
        handle.bind_turn_identity(TurnIdentity(TURN_ID, order))
        state._active_turns[THREAD_ID] = handle
        return handle

    yield start
    state._active_turns.pop(THREAD_ID, None)


async def _begin_restart() -> str:
    from automation import restart

    started = await restart.begin_restart_drain("test restart", allow_hard_cap=True)
    assert started["controlled"] == [THREAD_ID]
    return started["operation_id"]


async def _give_up(operation_id: str, *, cancelled: bool) -> None:
    from automation import restart

    assert await restart.abort_restart_control(operation_id, cancelled=cancelled)
    await asyncio.gather(*release_detached_tasks())


def _registrations() -> list[tuple]:
    from infra.database import get_db

    db = get_db()
    try:
        return [tuple(row) for row in db.execute(
            "SELECT thread_id,turn_id,reason,status FROM restart_wake_registrations"
        )]
    finally:
        db.close()


async def _run(monkeypatch, handle, *, fake_call, fake_execute) -> list[object]:
    from infra.db_async import run_in_db

    events: list[object] = []
    await _run_boundary_turn(
        monkeypatch, fake_call=fake_call, fake_execute=fake_execute,
        safe_boundary=lambda _remaining: None, events=events,
        cancel_event=handle, run_in_db=run_in_db,
    )
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [True, False], ids=["cancelled", "failed"])
async def test_turn_in_a_tool_carries_on_after_the_restart_is_given_up(
    running_turn, monkeypatch, cancelled,
):
    handle = await running_turn()
    calls = 0

    async def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return _response(tool_calls=calls == 1, content="working" if calls == 1 else "done"), False

    async def fake_execute(*_args, **_kwargs):
        operation_id = await _begin_restart()
        assert handle.restart_pending is True
        await _give_up(operation_id, cancelled=cancelled)
        return [
            {"role": "assistant", "content": "working", "tool_calls": []},
            {"role": "tool", "tool_call_id": "tool-1", "content": "finished"},
        ]

    events = await _run(monkeypatch, handle, fake_call=fake_call, fake_execute=fake_execute)

    assert calls == 2
    assert events[-2:] == ["text", "turn_complete"]
    assert not handle.is_set()
    assert _registrations() == []


@pytest.mark.asyncio
async def test_task_stopped_after_a_given_up_restart_stays_stopped(running_turn, monkeypatch):
    """Stop during a model call saves nothing the next start would wake."""
    from automation.restart_wakes import materialize_pending_registrations

    handle = await running_turn()

    async def fake_call(*_args, **_kwargs):
        await _give_up(await _begin_restart(), cancelled=True)
        handle.user_stop_requested = True
        handle.set()
        return None, False

    async def unexpected_execute(*_args, **_kwargs):
        raise AssertionError("a stopped model call has no tool batch")

    events = await _run(
        monkeypatch, handle, fake_call=fake_call, fake_execute=unexpected_execute,
    )

    assert events == ["turn_cancelled"]
    assert _registrations() == []
    assert materialize_pending_registrations() == ()


@pytest.mark.asyncio
async def test_a_release_that_ends_no_restart_leaves_the_mark(running_turn):
    from automation import restart

    handle = await running_turn()
    operation_id = await _begin_restart()

    assert await restart.abort_restart_control("another-operation", cancelled=True) is False
    assert handle.restart_pending is True

    await _give_up(operation_id, cancelled=True)
    assert handle.restart_pending is False


@pytest.mark.asyncio
async def test_a_rollback_refused_because_the_restart_goes_ahead_leaves_the_mark(running_turn):
    from automation import restart, self_restart

    handle = await running_turn()
    operation_id = await _begin_restart()
    assert self_restart.adopt_for_resume() == operation_id

    assert await restart.abort_restart_control(operation_id, before_resume=True) is False
    assert self_restart.in_flight_request()["id"] == operation_id
    assert handle.restart_pending is True

    await _give_up(operation_id, cancelled=False)
    assert handle.restart_pending is False


@pytest.mark.asyncio
async def test_turns_marked_after_the_restart_was_given_up_are_cleared(running_turn, monkeypatch):
    """The restart ends between the start of steering and the marking of turns."""
    from automation import restart, self_restart

    handle = await running_turn()
    steer_turns = restart._steer_turns

    async def given_up_first(turns):
        await _give_up(self_restart.in_flight_request()["id"], cancelled=True)
        outcomes = await steer_turns(turns)
        assert handle.restart_pending is True
        return outcomes

    monkeypatch.setattr(restart, "_steer_turns", given_up_first)
    with pytest.raises(RuntimeError, match="changed before steering settled"):
        await restart.begin_restart_drain("test restart", allow_hard_cap=True)

    assert handle.restart_pending is False


@pytest.mark.asyncio
async def test_a_slow_release_leaves_the_next_restarts_mark(running_turn, monkeypatch):
    """A second restart starts after the first one's release commits, before it returns."""
    from automation import restart, self_restart
    from infra import database

    handle = await running_turn()
    first = await _begin_restart()
    checkpoint_after_write = database.checkpoint_after_write
    held, go = threading.Event(), threading.Event()

    def slow_checkpoint(connection):
        if not held.is_set() and self_restart.in_flight_request() is None:
            held.set()
            go.wait(20)
        return checkpoint_after_write(connection)

    monkeypatch.setattr(database, "checkpoint_after_write", slow_checkpoint)
    release = asyncio.create_task(restart.abort_restart_control(first, cancelled=True))
    try:
        assert await asyncio.to_thread(held.wait, 10)
        second = await _begin_restart()
    finally:
        go.set()
    assert await release
    await asyncio.gather(*release_detached_tasks())

    assert self_restart.in_flight_request()["id"] == second
    assert handle.restart_pending is True
    await _give_up(second, cancelled=True)
    assert handle.restart_pending is False


@pytest.mark.asyncio
async def test_a_late_start_leaves_the_next_restarts_mark(running_turn, monkeypatch):
    """The first start marks turns only after a second restart has marked them."""
    from automation import restart, self_restart

    handle = await running_turn()
    steer_turns = restart._steer_turns
    second: list[str] = []

    async def overtaken(turns):
        monkeypatch.setattr(restart, "_steer_turns", steer_turns)
        await _give_up(self_restart.in_flight_request()["id"], cancelled=True)
        second.append(await _begin_restart())
        return await steer_turns(turns)

    monkeypatch.setattr(restart, "_steer_turns", overtaken)
    with pytest.raises(RuntimeError, match="changed before steering settled"):
        await restart.begin_restart_drain("test restart", allow_hard_cap=True)

    assert self_restart.in_flight_request()["id"] == second[0]
    assert handle.restart_pending is True
    await _give_up(second[0], cancelled=True)
    assert handle.restart_pending is False
