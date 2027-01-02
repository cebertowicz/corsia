"""A Stop that lands while Codex is still starting a Turn, before its first message reaches the app-server.

``test_stop_while_starting.py`` covers Claude Code and says what each Stop does to the message. Codex binds
and settles its Turns through code of its own, so the same two endings are checked at each point of its start.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from codex_runtime_fixtures import _make_mock_app_session, _reset_runtime
from test_feed_account_check_off_event_loop import HANG_GUARD, _until
from test_stop_during_first_check_by_sender import NOT_DELIVERED, _send_as_agent
from test_stop_while_starting import (  # noqa: F401 - shared record of what the chat was told
    FIRST,
    POINTS,
    _hello,
    _limit_stop,
    _person_stop,
    _turn_ended,
    shown,
)
from tests.background_tasks_helpers import drained  # noqa: F401 - shared fixture


@pytest.fixture
def codex(main_db, monkeypatch):
    """A Codex chat whose app-server is a stand-in that accepts every Turn it is given."""
    from infra import app_loop, thread_execution
    from infra.input_render import PreparedBatch
    from subagents import codex_dispatch, codex_runtime, codex_turn_spawn

    async def start_turn(*_args, on_write_observed=None, on_drain_confirmed=None, **_kwargs):
        for note in (on_write_observed, on_drain_confirmed):
            if note is not None:
                note()
        return True

    def session(**_kwargs):
        made = _make_mock_app_session("provider-main")
        made._closing = False
        made.start = made.start_turn = start_turn
        return made

    async def prepare(batch, *, thread_row, target, **_kwargs):
        return PreparedBatch(thread_row, target, "codex", False, "hello", None, [], None, None, None, {}, batch=batch)

    def payload(**kwargs):
        return SimpleNamespace(
            provider_text=kwargs["text"], continuity_accounting=None, history_items=(), tool_registry=object(),
            dynamic_tools=(), reconstruction=SimpleNamespace(snapshot=SimpleNamespace(to_dict=dict)),
        )

    _reset_runtime()
    main_db.execute("UPDATE threads SET model='codex/gpt-5-codex' WHERE id='main-1'")
    main_db.commit()
    monkeypatch.setattr("infra.send_effects._schedule_title_effect", lambda *_a: None)
    monkeypatch.setattr("subagents.codex_app_server.CodexAppServerSession", session)
    monkeypatch.setattr(codex_dispatch, "_require_prepared_provider_fit", lambda *_a: None)
    monkeypatch.setattr(codex_runtime, "ensure_connection_available", lambda *_a, **_k: None)
    monkeypatch.setattr(codex_runtime, "_prepare_dispatch_context", AsyncMock(return_value=(None, True)))
    monkeypatch.setattr(codex_turn_spawn, "_resolve_spawn_payload", payload)
    monkeypatch.setattr(codex_turn_spawn, "_spawn_binary", lambda *_a: "codex")
    monkeypatch.setattr(thread_execution, "persist_prepared_installed_context", lambda *_a: None)
    monkeypatch.setattr(thread_execution, "record_dispatch_manifest", lambda *_a: None)
    monkeypatch.setattr(thread_execution, "_prepare_batch", prepare)
    yield app_loop
    _reset_runtime()


def _limit(*, reached: bool) -> None:
    """Save what Codex reports of the account's plan limit, as the app does before it stops Turns and when it lifts."""
    from connections.harness_usage import record_rate_limits_read
    from vendor_account_fixtures import default_receipt

    record_rate_limits_read(
        {"ordinaryUsageAllowed": not reached, "rateLimits": {}}, provider="codex", receipt=default_receipt("codex"))


def _hold(monkeypatch, point: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first Codex start that reaches ``point`` until the second event is set."""
    from core import turn_core
    from infra import thread_execution
    from subagents import codex_turn_settlement, codex_turn_spawn

    owner, name = {
        "prepare": (thread_execution, "_prepare_batch"),
        "fenced": (thread_execution, "_dispatch_prepared"),
        "start": (codex_turn_spawn, "_configure_spec_app_server_input"),
        "bind": (codex_turn_settlement, "bind_preadmitted_turn"),
        "bound": (turn_core, "run_in_db"),  # its first use reads whether the Turn just bound is still open
        "fit": (codex_turn_spawn, "_maintain_codex_initial_boundary"),
    }[point]
    real, entered, release = getattr(owner, name), asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)
    return entered, release


@pytest.mark.asyncio
@pytest.mark.parametrize("first", FIRST)
@pytest.mark.parametrize("stop", [_person_stop, _limit_stop])
@pytest.mark.parametrize("point", [*POINTS, "bound"])
async def test_the_stop_decides_what_happens_to_the_message_and_the_chat_goes_on(
    main_db, codex, shown, monkeypatch, drained, point, stop, first,  # noqa: F811
):
    from core.stop_causes import being_stopped
    from infra.send_service import send_thread_input
    from subagents import live_registry
    from subagents.codex_runtime_state import _LIVE

    def stop_reached_the_start() -> bool:
        live = _LIVE.get("main-1")
        bound = live is not None and live.corsia_turn is not None
        return live.checkpoint_wait_scope.stop_requested if bound else being_stopped(turn_id)

    monkeypatch.setattr(codex, "_LOOP", asyncio.get_running_loop())  # the app sets this at startup
    if first == FIRST[0]:
        monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)
    entered, release = _hold(monkeypatch, point)
    call = _send_as_agent(main_db)
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    turn_id = main_db.execute("SELECT id FROM active_turns WHERE thread_id='main-1'").fetchone()["id"]

    if stop is _limit_stop:
        _limit(reached=True)
    stopping = asyncio.create_task(stop(turn_id))
    await _until(lambda: _turn_ended(main_db, turn_id) or (first == FIRST[1] and stop_reached_the_start()))
    release.set()
    await asyncio.wait({call, stopping}, timeout=HANG_GUARD)

    assert call.done() and not call.cancelled()
    if stop is _person_stop:
        assert call.result().startswith(NOT_DELIVERED), call.result()
        assert _hello(main_db)["delivery_state"] == "cancelled"
        # A Stop can answer before its clean-up releases the stopped start; a message sent in between is held.
        await _until(lambda: "main-1" not in _LIVE)
        chat = dict(main_db.execute("SELECT * FROM threads WHERE id='main-1'").fetchone())
        await asyncio.wait_for(
            send_thread_input("main-1", chat, "next", input_id="next", native_mode="event"), HANG_GUARD)
        await _until(lambda: main_db.execute(
            "SELECT delivery_state FROM messages WHERE id='next'").fetchone()[0] == "delivered")
    else:
        assert not call.result().startswith("Error"), call.result()
        assert _hello(main_db)["delivery_state"] == "queued"
        await _until(lambda: shown(main_db))
        _limit(reached=False)
        await _until(lambda: _hello(main_db)["delivery_state"] == "delivered")
    await _until(lambda: shown(main_db))
