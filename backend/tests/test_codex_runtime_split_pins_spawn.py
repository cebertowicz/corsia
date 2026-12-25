"""Pin Codex runtime spawn behaviour."""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from codex_runtime_fixtures import _reset_runtime, _run


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


# --- _spawn_turn -------------------------------------------------------------


def _spawn_kwargs() -> dict:
    """Distinct sentinels for every forwarded argument."""
    return dict(
        successor_turn_id="turn-successor",
        current_input_message_id="msg-anchor",
        codex_thread_id="provider-handle",
        binary="requested-binary",
        model="transport-model",
        catalog_model_id="codex/catalog-model",
        windows=SimpleNamespace(effective=4321),
        expected_reported_model="reported-model",
        harness="codex-alt",
        prepared_context=object(),
        refresh_prepared_context=object(),
        working_dir="/work/dir",
        project_id="project-1",
        effort="high",
        broadcast=object(),
        mark_accepted=object(),
        mark_ambiguous=object(),
        settle_delivery=object(),
        transfer_delivery_to_turn=object(),
        settle_delivery_terminal=object(),
        continuing_wait_scope=object(),
        preadmitted_turn=object(),
        media_projection=object(),
        held_lock=asyncio.Lock(),
    )


def _wire_spawn(monkeypatch):
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    payload = SimpleNamespace(
        provider_text="provider text",
        reconstruction=SimpleNamespace(
            snapshot=SimpleNamespace(to_dict=lambda: {"snapshot_id": "snap-1"})
        ),
        continuity_accounting=object(),
        history_items=object(),
        tool_registry=object(),
        dynamic_tools=object(),
    )
    seen: dict = {}

    def spawn_binary(binary, db):
        seen["binary"] = (binary, db)
        return "resolved-binary"

    async def run_in_db(fn, **kwargs):
        seen["resolve"] = (fn, kwargs)
        return payload

    def runtime_epoch(prepared, thread_id, db):
        seen["epoch"] = (prepared, thread_id, db)
        return 77

    forwarded = AsyncMock(return_value="spawned-identity")
    resolver = object()
    monkeypatch.setattr(codex_turn_spawn, "_spawn_binary", spawn_binary)
    monkeypatch.setattr(codex_turn_spawn, "_resolve_spawn_payload", resolver)
    monkeypatch.setattr(codex_turn_spawn, "run_in_db", run_in_db)
    monkeypatch.setattr(codex_turn_spawn, "_spawn_runtime_epoch", runtime_epoch)
    monkeypatch.setattr(codex_turn_spawn, "_spawn_app_server_turn", forwarded)
    return payload, seen, forwarded, resolver


def test_spawn_turn_forwards_every_argument_to_the_app_server_spawn(monkeypatch):
    from subagents import codex_runtime

    payload, seen, forwarded, _resolver = _wire_spawn(monkeypatch)
    kwargs = _spawn_kwargs()

    result = _run(codex_runtime._spawn_turn("sp-thread", "raw user text", **kwargs))

    assert result == "spawned-identity"
    assert forwarded.await_args.args == ("sp-thread", "provider text")
    assert forwarded.await_args.kwargs == {
        "current_user_text": "raw user text",
        "successor_turn_id": kwargs["successor_turn_id"],
        "codex_thread_id": kwargs["codex_thread_id"],
        "binary": "resolved-binary",
        "working_dir": kwargs["working_dir"],
        "project_id": kwargs["project_id"],
        "effort": kwargs["effort"],
        "broadcast": kwargs["broadcast"],
        "context_snapshot": {"snapshot_id": "snap-1"},
        "continuity_accounting": payload.continuity_accounting,
        "history_items": payload.history_items,
        "tool_registry": payload.tool_registry,
        "dynamic_tools": payload.dynamic_tools,
        "model": kwargs["model"],
        "catalog_model_id": kwargs["catalog_model_id"],
        "runtime_context_epoch": 77,
        "windows": kwargs["windows"],
        "expected_reported_model": kwargs["expected_reported_model"],
        "harness": kwargs["harness"],
        "mark_accepted": kwargs["mark_accepted"],
        "mark_ambiguous": kwargs["mark_ambiguous"],
        "settle_delivery": kwargs["settle_delivery"],
        "transfer_delivery_to_turn": kwargs["transfer_delivery_to_turn"],
        "settle_delivery_terminal": kwargs["settle_delivery_terminal"],
        "continuing_wait_scope": kwargs["continuing_wait_scope"],
        "preadmitted_turn": kwargs["preadmitted_turn"],
        "media_projection": kwargs["media_projection"],
        "prepared_context": kwargs["prepared_context"],
        "refresh_prepared_context": kwargs["refresh_prepared_context"],
        "client_message_id": kwargs["current_input_message_id"],
        "db": None,
        "held_lock": kwargs["held_lock"],
    }


def test_spawn_turn_resolves_payload_in_its_own_db_from_the_caller_values(monkeypatch):
    from subagents import codex_runtime

    _payload, seen, _forwarded, resolver = _wire_spawn(monkeypatch)
    kwargs = _spawn_kwargs()

    _run(codex_runtime._spawn_turn("sp-resolve", "raw user text", **kwargs))

    fn, resolve_kwargs = seen["resolve"]
    assert fn is resolver
    assert resolve_kwargs == {
        "thread_id": "sp-resolve",
        "text": "raw user text",
        "current_input_message_id": kwargs["current_input_message_id"],
        "codex_thread_id": kwargs["codex_thread_id"],
        "catalog_model_id": kwargs["catalog_model_id"],
        "context_window": 4321,
        "prepared_context": kwargs["prepared_context"],
        "working_dir": kwargs["working_dir"],
        "project_id": kwargs["project_id"],
        "manifest_turn_id": kwargs["successor_turn_id"],
        "harness": kwargs["harness"],
        "transport_model": kwargs["model"],
        "expected_reported_model": kwargs["expected_reported_model"],
        "db": None,
    }
    assert seen["binary"] == ("requested-binary", None)
    assert seen["epoch"] == (kwargs["prepared_context"], "sp-resolve", None)


def test_spawn_turn_defaults_reach_the_app_server_spawn_unchanged(monkeypatch):
    from llm.context_window import WindowFacts
    from subagents import codex_runtime

    _payload, seen, forwarded, _resolver = _wire_spawn(monkeypatch)

    _run(
        codex_runtime._spawn_turn(
            "sp-defaults", "text", successor_turn_id="t1", held_lock=asyncio.Lock()
        )
    )

    sent = forwarded.await_args.kwargs
    assert seen["binary"] == (None, None)
    assert sent["harness"] == "codex"
    assert sent["windows"] == WindowFacts(None, None)
    assert sent["client_message_id"] is None
    assert sent["codex_thread_id"] is None
    assert sent["preadmitted_turn"] is None
    assert sent["db"] is None


def test_spawn_turn_refuses_a_borrowed_db_before_any_work(monkeypatch):
    from subagents import codex_runtime

    _payload, seen, forwarded, _resolver = _wire_spawn(monkeypatch)

    with pytest.raises(
        RuntimeError, match="Codex async acceptance requires an owned DB connection"
    ):
        _run(
            codex_runtime._spawn_turn(
                "sp-db", "text", successor_turn_id="t1", db=object(),
                held_lock=asyncio.Lock(),
            )
        )

    assert seen == {}
    forwarded.assert_not_called()


# --- _spawn_app_server_turn --------------------------------------------------


def _app_server_kwargs() -> dict:
    return dict(
        current_user_text="user text",
        successor_turn_id="turn-successor",
        codex_thread_id="provider-handle",
        binary="codex-binary",
        working_dir="/work/dir",
        broadcast=object(),
        project_id="project-1",
        effort="medium",
        context_snapshot={"snapshot_id": "snap"},
        continuity_accounting=object(),
        history_items=({"role": "user"},),
        tool_registry=object(),
        dynamic_tools=({"name": "tool"},),
        model="transport-model",
        catalog_model_id="codex/catalog-model",
        runtime_context_epoch=9,
        windows=SimpleNamespace(effective=1),
        expected_reported_model="reported-model",
        harness="codex-alt",
        mark_accepted=object(),
        mark_ambiguous=object(),
        settle_delivery=object(),
        transfer_delivery_to_turn=object(),
        settle_delivery_terminal=object(),
        continuing_wait_scope=object(),
        preadmitted_turn=object(),
        media_projection=object(),
        prepared_context=object(),
        refresh_prepared_context=object(),
        client_message_id="msg-anchor",
        held_lock=asyncio.Lock(),
    )


def _capture_run(monkeypatch):
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    run = AsyncMock(return_value="ran-identity")
    monkeypatch.setattr(codex_turn_spawn, "_run_app_server_turn", run)
    return run


def test_app_server_spawn_builds_a_spec_carrying_each_value_in_its_own_field(
    monkeypatch,
):
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    run = _capture_run(monkeypatch)
    kwargs = _app_server_kwargs()

    result = _run(
        codex_turn_spawn._spawn_app_server_turn("as-thread", "provider text", **kwargs)
    )

    assert result == "ran-identity"
    spec = run.await_args.args[0]
    expected = dict(kwargs)
    expected["thread_id"] = "as-thread"
    expected["text"] = "provider text"
    expected["db"] = None
    assert {f.name for f in dataclasses.fields(spec)} == set(expected)
    for field in dataclasses.fields(spec):
        assert getattr(spec, field.name) is expected[field.name], field.name


def test_app_server_spawn_spec_defaults_when_optional_values_are_omitted(monkeypatch):
    from llm.context_window import WindowFacts
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    run = _capture_run(monkeypatch)
    _run(
        codex_turn_spawn._spawn_app_server_turn(
            "as-defaults",
            "text",
            current_user_text="user",
            successor_turn_id="t1",
            codex_thread_id=None,
            binary="codex",
            working_dir=None,
            broadcast=None,
            held_lock=asyncio.Lock(),
        )
    )

    spec = run.await_args.args[0]
    assert spec.windows == WindowFacts(None, None)
    assert spec.harness == "codex"
    assert spec.runtime_context_epoch == 0
    assert spec.history_items == ()
    assert spec.dynamic_tools is None
    assert spec.project_id is None
    assert spec.effort is None
    assert spec.client_message_id is None
    assert spec.continuing_wait_scope is None
    assert spec.preadmitted_turn is None
    assert spec.db is None
