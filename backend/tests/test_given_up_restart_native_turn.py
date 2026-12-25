"""A restart that is given up leaves running native turns as they were."""

from __future__ import annotations

import asyncio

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
