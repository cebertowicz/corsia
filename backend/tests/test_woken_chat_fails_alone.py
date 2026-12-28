"""A finished Turn can start other chats; one that can't start never stops another, or the chat that finished."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cc_runtime_fixtures import fake_claude  # noqa: F401
from test_feed_account_check_off_event_loop import HANG_GUARD, check  # noqa: F401


def _settlement(**fields):
    from core.turn_core import TerminalResult, TerminalSettlement

    return TerminalSettlement(TerminalResult.APPLIED, "child-1", **fields)


@pytest.fixture
def two_woken_chats(main_db, fake_claude, check, monkeypatch):  # noqa: F811
    """Two idle chats, each with one queued wake; ``refuse`` makes the first start raise."""
    from infra.input_admission import accept_thread_input

    starts = SimpleNamespace(count=0, refuse=None)

    def resolve(*_args):
        starts.count += 1
        if starts.refuse is not None and starts.count == 1:
            raise starts.refuse
        return fake_claude

    monkeypatch.setattr("subagents.cc_runtime_resume._resolve_binary", resolve)
    monkeypatch.setattr("infra.send_effects._schedule_title_effect", lambda *_args: None)
    main_db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) "
                    "VALUES ('next-1', 'steve', 'claude-code/opus', 't', 't')")
    for thread_id, message_id in (("main-1", "wake-1"), ("next-1", "wake-2")):
        accept_thread_input(thread_id, role="user", content=message_id, intent="apply_now",
                            message_id=message_id, created_at="t1", db=main_db)
    main_db.commit()

    def states():
        return dict(main_db.execute(
            "SELECT id, delivery_state FROM messages WHERE id IN ('wake-1','wake-2')").fetchall())

    return SimpleNamespace(starts=starts, states=states)


async def _finish_turn_on_claude_code(**fields):
    """Drive a finished chat's settlement as Claude Code does; its error, and whether its process survived."""
    from subagents.cc_stream_control import start_terminal_driver

    process = await asyncio.create_subprocess_exec("sleep", "60")
    session = SimpleNamespace(corsia_thread_id="child-1", _proc=process, _terminal_driver=None)
    try:
        driver = start_terminal_driver(session, _settlement(wake_thread_ids=("main-1", "next-1"), **fields))
        await asyncio.wait_for(asyncio.wait({driver}), HANG_GUARD)
        error = driver.exception()
        if error is None:
            await asyncio.sleep(0)  # the watcher that would kill the process runs as a callback
            return None, process.returncode is None
        await asyncio.wait_for(process.wait(), HANG_GUARD)
        return error, False
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["none", "error", "rejected"])
async def test_a_woken_chat_that_cant_start_stops_nothing_else(two_woken_chats, refusal):
    from infra.send_types import SendRejected

    two_woken_chats.starts.refuse = {
        "none": None, "error": RuntimeError("Claude Code is not installed"),
        "rejected": SendRejected(409, "refused"),
    }[refusal]

    error, process_alive = await _finish_turn_on_claude_code()

    assert error is None and process_alive
    first = "delivered" if refusal == "none" else "failed"
    assert two_woken_chats.states() == {"wake-1": first, "wake-2": "delivered"}


@pytest.mark.asyncio
async def test_the_finished_chats_own_failure_still_starts_the_others(two_woken_chats, monkeypatch):
    """Its own next Turn failing is still its own error; the chats it woke start anyway."""
    import infra.thread_execution as execution

    real = execution.drive_turn_admission

    async def admission(item):
        if item == "own-next-turn":
            raise RuntimeError("own next Turn could not start")
        return await real(item)

    monkeypatch.setattr(execution, "drive_turn_admission", admission)

    error, _process_alive = await _finish_turn_on_claude_code(successor="own-next-turn")

    assert str(error) == "own next Turn could not start"
    assert two_woken_chats.states() == {"wake-1": "delivered", "wake-2": "delivered"}


@pytest.fixture
def owners(monkeypatch):
    """Record every start; the first owner's raises."""
    import infra.failed_wake_surface as surface
    import infra.thread_execution as execution

    driven: list[str] = []

    async def drive(thread_id):
        driven.append(thread_id)
        if thread_id == "owner-1":
            raise RuntimeError("could not start")

    monkeypatch.setattr(execution, "drive_thread", drive)
    monkeypatch.setattr("infra.plan_limit_continue.unanswered_rerun_notices", lambda _ids: [])
    monkeypatch.setattr(surface, "_owners_holding_reports", lambda _ids: ["owner-1", "owner-2"])
    return driven


@pytest.mark.asyncio
async def test_failed_messages_owners_are_told_whatever_else_fails(owners, monkeypatch, caplog):
    import infra.thread_execution as execution
    from core.turn_core import drive_turn_settlement

    async def broken(_item):
        raise RuntimeError("own next Turn could not start")

    monkeypatch.setattr(execution, "drive_turn_admission", broken)

    with pytest.raises(RuntimeError, match="own next Turn"):
        await drive_turn_settlement(_settlement(successor="next", failed_message_ids=("lost",)))

    assert owners == ["owner-1", "owner-2"]
    assert "RuntimeError: could not start" in caplog.text  # the log is this failure's only record


@pytest.mark.asyncio
async def test_a_failed_model_switch_still_tells_the_owners(owners, monkeypatch):
    from infra import turn_admission_driver
    from infra.thread_input_types import FailedInputBatch

    async def broadcast(*_args):
        return None

    async def switch(_thread_id):
        raise RuntimeError("switch failed")

    monkeypatch.setattr(turn_admission_driver, "broadcast_message_rows", broadcast)
    monkeypatch.setattr("thread.model_pending.drive_pending_model_switch", switch)

    with pytest.raises(RuntimeError, match="switch failed"):
        await turn_admission_driver.drive_turn_admission(FailedInputBatch("child-1", ("lost",), "refused"))

    assert owners == ["owner-1", "owner-2"]


@pytest.mark.asyncio
async def test_a_cancel_while_an_owner_starts_still_tells_the_failed_childs_parent(owners, monkeypatch):
    import infra.thread_execution as execution
    from infra import turn_admission_driver
    from infra.thread_input_types import FailedInputBatch

    starting = asyncio.Event()

    async def nothing(*_args):
        return None

    async def drive(thread_id):
        owners.append(thread_id)
        if thread_id == "owner-1":
            starting.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(execution, "drive_thread", drive)
    monkeypatch.setattr(turn_admission_driver, "broadcast_message_rows", nothing)
    monkeypatch.setattr("thread.model_pending.drive_pending_model_switch", nothing)
    batch = FailedInputBatch("child-1", ("lost",), "refused", (("parent",), False))

    task = asyncio.create_task(turn_admission_driver.drive_turn_admission(batch))
    await asyncio.wait_for(starting.wait(), HANG_GUARD)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, HANG_GUARD)

    assert owners == ["owner-1", "parent"]


@pytest.mark.asyncio
async def test_a_discarded_settlement_awaits_nothing_more(owners, monkeypatch):
    """Closing a parked drive must not await again: Python raises if it does."""
    import infra.thread_execution as execution

    class Parked:
        def __await__(self):
            yield

    async def park(_item):
        await Parked()

    async def reported(_settlement):
        return None

    monkeypatch.setattr(execution, "drive_turn_admission", park)
    monkeypatch.setattr(execution, "report_terminal_unknown", reported)
    drive = execution.drive_terminal_settlement(
        _settlement(successor="next", wake_thread_ids=("woken",), failed_message_ids=("lost",)))
    drive.send(None)

    drive.close()

    assert owners == []
