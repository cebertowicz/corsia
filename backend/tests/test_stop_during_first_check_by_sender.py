"""A Stop before a chat's first message is written, seen by whoever sent the message.

The send runs in its sender's own task. Stop ends the recipient's Turn, so the sender must neither be
cancelled nor be shown a failure Stop already accounts for. The socket's main-chat send is covered in
``test_feed_account_check_off_event_loop.py``; here the sender is another chat's tool call, or a
person writing to a worker's chat.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cc_runtime_fixtures import fake_claude  # noqa: F401 - shared process fixture
from subagents.cc_runtime_state import _LIVE
from test_feed_account_check_off_event_loop import (  # noqa: F401 - shared check fixture
    HANG_GUARD,
    _until,
    check,
)

USER = {"id": "steve"}
NOT_DELIVERED = "Error: The message was not delivered: the chat was stopped before the message reached it."


@pytest.fixture
def first_check(main_db, fake_claude, check, monkeypatch):  # noqa: F811
    """Real sends over a real process, each held in its first account check."""
    monkeypatch.setattr("subagents.cc_runtime_resume._resolve_binary", lambda *_args: fake_claude)
    monkeypatch.setattr("infra.send_effects._schedule_title_effect", lambda *_args: None)
    check.held = True
    return check


def _add_chat(db, thread_id: str, spawned_by: str | None = None) -> None:
    db.execute(
        "INSERT INTO threads (id, user_id, model, spawned_by, created_at, updated_at) "
        "VALUES (?, 'steve', 'claude-code/opus', ?, 't', 't')", (thread_id, spawned_by),
    )
    db.commit()


def _send_as_agent(db) -> asyncio.Task:
    """Another chat's agent sends ``main-1`` its first message through the real tool registry."""
    from tests.plan_execution_helpers import execute_as, open_turn, selected_plan
    from tools.delegate_send import DelegateSendTool
    from tools.registry import ToolRegistry

    _add_chat(db, "sender")
    selected_plan(db, "sender")
    registry = ToolRegistry()
    registry.register(DelegateSendTool())
    return asyncio.create_task(execute_as(
        registry, open_turn(db, "sender", "sender-turn"), "sender", "delegate_send",
        {"thread_id": "main-1", "message": "hello"},
    ))


async def _stop_in_check(check, thread_id: str, stop):  # noqa: F811
    """Stop ``thread_id`` while its check runs, then let the check end; return the stopped session."""
    await check.running()
    live = _LIVE.get(thread_id)
    stopping = stop(live.corsia_turn.turn_id)
    await _until(lambda: live.session._closing)
    check.release.set()
    return live.session, stopping


async def _assert_stopped_unwritten(db, thread_id: str, session) -> None:
    await _until(lambda: _LIVE.get(thread_id) is None)
    assert session.input_frame_log == []
    [row] = db.execute(
        "SELECT delivery_state FROM messages WHERE thread_id=? AND role='user'", (thread_id,),
    ).fetchall()
    [turn] = db.execute("SELECT status FROM active_turns WHERE thread_id=?", (thread_id,)).fetchall()
    assert (row["delivery_state"], turn["status"]) == ("cancelled", "cancelled")


@pytest.mark.asyncio
async def test_an_agents_send_gets_an_error_string_and_its_own_task_goes_on(main_db, first_check):
    import ws as ws_mod

    call = _send_as_agent(main_db)
    session, _ = await _stop_in_check(
        first_check, "main-1", lambda turn_id: ws_mod._handle_stop(USER, "main-1", turn_id),
    )
    await asyncio.wait({call}, timeout=HANG_GUARD)

    assert not call.cancelled(), "Stop on the recipient ended its sender's tool call as cancelled"
    assert call.result().startswith(NOT_DELIVERED)
    await _assert_stopped_unwritten(main_db, "main-1", session)


@pytest.mark.asyncio
async def test_a_stop_before_the_feed_gives_the_sender_the_same_error(main_db, first_check, monkeypatch):
    """The Stop lands while the first message's context is still being fitted, before any feed."""
    import ws as ws_mod
    from subagents import cc_feed

    entered, release = asyncio.Event(), asyncio.Event()
    fit = cc_feed._maintain_initial_boundary

    async def held_fit(*args, **kwargs):
        entered.set()
        await release.wait()
        return await fit(*args, **kwargs)

    monkeypatch.setattr(cc_feed, "_maintain_initial_boundary", held_fit)
    call = _send_as_agent(main_db)
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    live = _LIVE.get("main-1")
    ws_mod._handle_stop(USER, "main-1", live.corsia_turn.turn_id)
    await _until(lambda: live.checkpoint_wait_scope.stop_requested)
    release.set()
    await asyncio.wait({call}, timeout=HANG_GUARD)

    assert not call.cancelled(), "Stop on the recipient ended its sender's tool call as cancelled"
    assert call.result().startswith(NOT_DELIVERED)
    await _assert_stopped_unwritten(main_db, "main-1", live.session)


@pytest.mark.asyncio
async def test_a_persons_message_to_a_workers_chat_sends_no_error_to_the_socket(main_db, first_check):
    import ws as ws_mod

    _add_chat(main_db, "child-1", spawned_by="main-1")
    socket = SimpleNamespace(send_json=AsyncMock())
    send = asyncio.create_task(ws_mod._handle_subagent_feed(
        socket, USER, "child-1", "hello", [], False, "input-1",
    ))
    session, stopping = await _stop_in_check(first_check, "child-1", lambda turn_id: asyncio.create_task(
        ws_mod._handle_subagent_stop(socket, USER, "child-1", turn_id)))
    await asyncio.wait_for(send, HANG_GUARD)
    await asyncio.wait_for(stopping, HANG_GUARD)

    sent = [call.args[0] for call in socket.send_json.await_args_list]
    assert [frame for frame in sent if frame["type"] == "error"] == []
    await _assert_stopped_unwritten(main_db, "child-1", session)


@pytest.mark.asyncio
@pytest.mark.parametrize("state, not_delivered", [
    ("unwritten", True), ("accepted", False), ("ambiguous", False), ("shutdown", False),
])
async def test_only_a_stop_proved_unwritten_says_not_delivered(monkeypatch, state, not_delivered):
    """A write that may have happened, or input a shutdown keeps for the next start, is never called undelivered."""
    from infra import shutdown_claims
    from infra.provider_write_evidence import ProviderWriteEvidence

    evidence = ProviderWriteEvidence(accepted=state == "accepted", ambiguous=state == "ambiguous")
    monkeypatch.setattr(shutdown_claims, "shutting_down", lambda: state == "shutdown")

    assert shutdown_claims.stopped_before_write(asyncio.CancelledError(), evidence) is not_delivered


def _queue(db, thread_id: str, message_id: str) -> None:
    from infra.input_admission import accept_thread_input

    accept_thread_input(thread_id, role="user", content=message_id, intent="apply_now",
                        message_id=message_id, created_at="t1", db=db)
    db.commit()


def _state(db, message_id: str) -> str:
    return db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()[0]


@pytest.mark.asyncio
async def test_a_stop_on_a_woken_chat_leaves_the_chat_that_woke_it_alone(main_db, first_check):
    """A finished Turn drives the chats it wakes in its own session's task, whose failure kills that session."""
    import ws as ws_mod
    from core.turn_core import TerminalResult, TerminalSettlement
    from subagents.cc_stream_control import start_terminal_driver

    _add_chat(main_db, "next-1")
    _queue(main_db, "main-1", "wake-1")
    _queue(main_db, "next-1", "wake-2")
    process = await asyncio.create_subprocess_exec("sleep", "60")
    finished = SimpleNamespace(corsia_thread_id="child-1", _proc=process, _terminal_driver=None)
    try:
        driver = start_terminal_driver(finished, TerminalSettlement(
            TerminalResult.APPLIED, "child-1", wake_thread_ids=("main-1", "next-1"),
        ))
        session, _ = await _stop_in_check(
            first_check, "main-1", lambda turn_id: ws_mod._handle_stop(USER, "main-1", turn_id),
        )
        await asyncio.wait({driver}, timeout=HANG_GUARD)
        await asyncio.sleep(0)  # the driver's own observer runs

        assert driver.done() and not driver.cancelled() and driver.exception() is None
        assert process.returncode is None, "Stop on the woken chat killed the finished chat's process"
        await _assert_stopped_unwritten(main_db, "main-1", session)
        await _until(lambda: _state(main_db, "wake-2") == "delivered")  # the next wake is still driven
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


@pytest.mark.asyncio
async def test_a_stop_on_an_earlier_input_does_not_call_the_senders_own_undelivered(main_db, first_check):
    """A send may run only an earlier input's Turn, here because a held one is between; its Stop isn't this message's."""
    import ws as ws_mod
    from infra.send_service import send_thread_input
    from infra.send_types import InboxQueuedInput

    _queue(main_db, "main-1", "earlier")
    _queue(main_db, "main-1", "held")
    main_db.execute("UPDATE messages SET write_outcome='proved_no_write', delivery_error='held' WHERE id='held'")
    main_db.commit()
    row = dict(main_db.execute("SELECT * FROM threads WHERE id='main-1'").fetchone())
    send = asyncio.create_task(send_thread_input("main-1", row, "mine", input_id="mine", native_mode="event"))
    await _stop_in_check(
        first_check, "main-1", lambda turn_id: ws_mod._handle_stop(USER, "main-1", turn_id),
    )
    result = await asyncio.wait_for(send, HANG_GUARD)

    assert isinstance(result, InboxQueuedInput) and result.receipt.message_id == "mine"
    assert _state(main_db, "earlier") == "cancelled"
    assert _state(main_db, "mine") == "queued"


@pytest.mark.asyncio
async def test_a_stop_after_a_pending_model_switch_still_tells_the_sender(main_db, first_check):
    """A pending switch, not the send itself, runs the sender's message; the sender is told all the same."""
    import ws as ws_mod
    from infra.model_switches import request_switch

    request_switch("main-1", "claude-code/sonnet", operation_id="switch-1", requested_at="t1", user_id="steve")
    call = _send_as_agent(main_db)
    session, _ = await _stop_in_check(
        first_check, "main-1", lambda turn_id: ws_mod._handle_stop(USER, "main-1", turn_id),
    )
    await asyncio.wait({call}, timeout=HANG_GUARD)

    assert not call.cancelled(), "Stop on the recipient ended its sender's tool call as cancelled"
    assert call.result().startswith(NOT_DELIVERED)
    await _assert_stopped_unwritten(main_db, "main-1", session)


@pytest.mark.asyncio
@pytest.mark.parametrize("driven_by, ending", [
    ("switch", "stopped"), ("limit", "stopped"), ("failed_prefix", "stopped"),
    ("switch", "failed"), ("limit", "failed"), ("failed_prefix", "failed"),
    ("switch", "taken_back"), ("limit", "taken_back"),
])
async def test_the_senders_own_row_decides_its_answer_whoever_drove_it(
    main_db, monkeypatch, driven_by, ending,
):
    """A message that ended undelivered is never answered "queued"; one taken back never had a Turn to stop."""
    from dataclasses import replace

    from connections import harness_usage
    from infra import send_service
    from infra.input_admission import input_delivery
    from infra.model_switches import request_switch
    from infra.queued_input_settlement import cancel_queued_input
    from infra.send_service import send_thread_input
    from infra.send_types import InboxQueuedInput, SendRejected, StoppedBeforeWrite
    from infra.thread_input_types import FailedInputBatch

    async def drive(thread_id):
        if ending == "taken_back":
            [revision] = main_db.execute("SELECT delivery_revision FROM messages WHERE id='mine'").fetchone()
            cancel_queued_input(thread_id, "mine", revision=revision, db=main_db)
        else:
            main_db.execute(
                "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch) "
                "VALUES ('ended-turn',?,0,'claude-code/sonnet',?,'t2','t3','boot')",
                (thread_id, "cancelled" if ending == "stopped" else "error"))
            main_db.execute(
                "UPDATE messages SET delivery_state=?,delivery_error='the reason',write_outcome='proved_no_write',"
                "active_turn_id='ended-turn' WHERE id='mine'", ("cancelled" if ending == "stopped" else "failed",))
        main_db.commit()

    monkeypatch.setattr("thread.model_pending.drive_pending_model_switch", drive)
    if driven_by == "limit":
        from vendor_account_fixtures import default_receipt

        harness_usage.record_limited(provider="claude-code", reason="weekly", resets_at=None, source="test",
                                     db=main_db, receipt=default_receipt("claude-code", db=main_db))
    else:
        request_switch("main-1", "claude-code/sonnet", operation_id="switch-1", requested_at="t1", user_id="steve")
    if driven_by == "failed_prefix":
        admit = send_service.admit_prepared_input
        _queue(main_db, "main-1", "earlier")

        async def admit_behind_a_failure(*args, **kwargs):
            failed = FailedInputBatch("main-1", ("earlier",), "plan admission failed")
            return replace(await admit(*args, **kwargs), batch=failed)

        monkeypatch.setattr(send_service, "admit_prepared_input", admit_behind_a_failure)
    row = dict(main_db.execute("SELECT * FROM threads WHERE id='main-1'").fetchone())
    send = send_thread_input("main-1", row, "mine", input_id="mine", native_mode="event")

    if ending == "stopped":
        with pytest.raises(StoppedBeforeWrite):
            await send
    elif ending == "failed":
        with pytest.raises(SendRejected, match="the reason") as rejected:
            await send
        assert rejected.value.metadata["cause"] == "input_delivery_failed"
    else:
        assert isinstance(await send, InboxQueuedInput)
    assert input_delivery("mine", db=main_db)[0] == ("failed" if ending == "failed" else "cancelled")
