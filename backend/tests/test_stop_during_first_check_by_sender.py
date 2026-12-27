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
