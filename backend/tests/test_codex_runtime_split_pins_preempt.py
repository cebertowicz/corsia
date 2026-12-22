"""Pin Codex runtime hard-preempt behaviour."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from codex_runtime_fixtures import _make_mock_app_session, _reset_runtime, _run


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


def _preempt_live(thread_id: str, *, untrusted: bool = False):
    from subagents import codex_runtime

    live = codex_runtime._LiveCodex(
        codex_thread_id=f"provider-{thread_id}",
        session=_make_mock_app_session(f"provider-{thread_id}"),
        parent_thread_id=None,
        name="codex",
    )
    live.provider_context_untrusted = untrusted
    codex_runtime._LIVE.put(thread_id, live)
    return live


@pytest.fixture
def preempt_seams(monkeypatch):
    from subagents import codex_runtime

    order: list[str] = []
    refreshed = object()
    seams = SimpleNamespace(
        order=order,
        refreshed=refreshed,
        quiesce=AsyncMock(side_effect=lambda *a, **k: order.append("quiesce") or True),
        fenced=AsyncMock(side_effect=lambda *a, **k: order.append("fenced") or True),
        artifacts=MagicMock(side_effect=lambda *a, **k: order.append("artifacts")),
        spawn=AsyncMock(side_effect=lambda *a, **k: order.append("spawn") or "replacement"),
        project=MagicMock(return_value="resolved-project"),
        work_dir=MagicMock(return_value="/resolved/work"),
        refresh=AsyncMock(return_value=refreshed),
    )
    monkeypatch.setattr(codex_runtime, "_quiesce_tool_turn", seams.quiesce)
    monkeypatch.setattr(codex_runtime, "_finish_fenced_live", seams.fenced)
    monkeypatch.setattr(codex_runtime, "_retire_registered_thread_artifacts", seams.artifacts)
    monkeypatch.setattr(codex_runtime, "_spawn_turn", seams.spawn)
    monkeypatch.setattr(codex_runtime, "get_thread_project_id", seams.project)
    monkeypatch.setattr(codex_runtime, "_working_dir_for_reconstruction", seams.work_dir)
    monkeypatch.setattr(
        codex_runtime, "_refresh_prepared_codex_context_after_boundary", seams.refresh
    )
    return seams


def _preempt(thread_id: str, live, **overrides):
    from subagents import codex_runtime

    kwargs = dict(
        successor_turn_id="turn-successor",
        text="new input",
        project_id=None,
        model="transport-model",
        held_lock=asyncio.Lock(),
    )
    kwargs.update(overrides)
    return _run(codex_runtime._hard_preempt_live_turn(thread_id, live, **kwargs))


def test_hard_preempt_refused_by_tool_drain_returns_none_without_replacement(
    preempt_seams,
):
    from subagents import codex_runtime

    live = _preempt_live("hp-drain")
    codex_runtime._CODEX_THREADS["hp-drain"] = "provider-keep"
    preempt_seams.quiesce.side_effect = None
    preempt_seams.quiesce.return_value = False

    assert _preempt("hp-drain", live) is None

    preempt_seams.fenced.assert_not_called()
    preempt_seams.spawn.assert_not_called()
    preempt_seams.artifacts.assert_not_called()
    assert codex_runtime._CODEX_THREADS["hp-drain"] == "provider-keep"


def test_hard_preempt_never_starts_a_parallel_turn_when_old_runtime_not_proven_dead(
    preempt_seams, caplog
):
    from subagents import codex_runtime

    live = _preempt_live("hp-alive")
    codex_runtime._CODEX_THREADS["hp-alive"] = "provider-keep"
    preempt_seams.fenced.side_effect = None
    preempt_seams.fenced.return_value = False

    with caplog.at_level(logging.ERROR, logger="subagents.codex_runtime"):
        assert _preempt("hp-alive", live) is None

    args = preempt_seams.fenced.await_args
    assert args.args[:3] == ("hp-alive", live, "interrupt_unconfirmed")
    preempt_seams.spawn.assert_not_called()
    assert codex_runtime._CODEX_THREADS["hp-alive"] == "provider-keep"
    assert any(
        "hp-alive old runtime not proven dead; refusing to start a parallel turn"
        in record.getMessage()
        for record in caplog.records
    )


def test_hard_preempt_clears_provider_handle_before_the_replacement_starts(
    preempt_seams,
):
    from subagents import codex_runtime

    live = _preempt_live("hp-handle")
    codex_runtime._CODEX_THREADS["hp-handle"] = "provider-old"
    seen: dict = {}

    async def spawn(*args, **kwargs):
        seen["handle"] = codex_runtime._CODEX_THREADS.get("hp-handle", "cleared")
        seen["order"] = list(preempt_seams.order)
        return "replacement"

    preempt_seams.spawn.side_effect = spawn

    assert _preempt("hp-handle", live) == "replacement"

    assert seen["handle"] == "cleared"
    assert seen["order"] == ["quiesce", "fenced", "artifacts"]


def test_hard_preempt_looks_up_project_when_none_and_keeps_an_explicit_one(
    preempt_seams,
):
    live = _preempt_live("hp-project")

    _preempt("hp-project", live, project_id=None)
    assert preempt_seams.project.call_args.args == ("hp-project",)
    assert preempt_seams.spawn.await_args.kwargs["project_id"] == "resolved-project"
    assert preempt_seams.spawn.await_args.kwargs["working_dir"] == "/resolved/work"
    assert preempt_seams.work_dir.call_args.args == ("resolved-project",)

    preempt_seams.project.reset_mock()
    _preempt("hp-project", live, project_id="explicit-project")
    assert preempt_seams.spawn.await_args.kwargs["project_id"] == "explicit-project"
    preempt_seams.project.assert_not_called()


def test_hard_preempt_replacement_spawn_receives_every_forwarded_value(preempt_seams):
    live = _preempt_live("hp-forward")
    windows = SimpleNamespace(effective=1)
    values = {
        name: object()
        for name in (
            "prepared_context", "refresh_prepared_context", "broadcast",
            "mark_accepted", "mark_ambiguous", "settle_delivery",
            "transfer_delivery_to_turn", "settle_delivery_terminal",
            "preadmitted_turn",
        )
    }
    lock = asyncio.Lock()

    result = _preempt(
        "hp-forward", live, current_input_message_id="msg-anchor",
        catalog_model_id="codex/model", windows=windows,
        expected_reported_model="reported", binary="bin", effort="low",
        project_id="p1", held_lock=lock, **values,
    )

    assert result == "replacement"
    call = preempt_seams.spawn.await_args
    assert call.args == ("hp-forward", "new input")
    expected = {
        "successor_turn_id": "turn-successor",
        "current_input_message_id": "msg-anchor",
        "codex_thread_id": None,
        "binary": "bin",
        "model": "transport-model",
        "catalog_model_id": "codex/model",
        "windows": windows,
        "expected_reported_model": "reported",
        "effort": "low",
        "working_dir": "/resolved/work",
        "project_id": "p1",
        "db": None,
        "held_lock": lock,
        **values,
        "prepared_context": preempt_seams.refreshed,
    }
    assert call.kwargs == expected
    refresh = preempt_seams.refresh.await_args
    assert refresh.args == ("hp-forward",)
    assert refresh.kwargs["previous_context"] is values["prepared_context"]
    assert refresh.kwargs["current_user_text"] == "new input"
    assert refresh.kwargs["target_catalog_id"] == "codex/model"
    assert refresh.kwargs["refresh_prepared_context"] is values["refresh_prepared_context"]


def test_hard_preempt_forgets_untrusted_context_once_a_trusted_replacement_lives(
    preempt_seams,
):
    from subagents import codex_runtime

    live = _preempt_live("hp-trust")
    codex_runtime._PROVIDER_CONTEXT_UNTRUSTED.add("hp-trust")

    async def spawn(*args, **kwargs):
        codex_runtime._LIVE.put("hp-trust", _preempt_live("hp-trust"))
        return "replacement"

    preempt_seams.spawn.side_effect = spawn

    assert _preempt("hp-trust", live) == "replacement"
    assert "hp-trust" not in codex_runtime._PROVIDER_CONTEXT_UNTRUSTED


def test_hard_preempt_keeps_untrusted_context_when_the_replacement_is_untrusted(
    preempt_seams,
):
    from subagents import codex_runtime

    live = _preempt_live("hp-untrusted")
    codex_runtime._PROVIDER_CONTEXT_UNTRUSTED.add("hp-untrusted")

    async def spawn(*args, **kwargs):
        codex_runtime._LIVE.put("hp-untrusted", _preempt_live("hp-untrusted", untrusted=True))
        return "replacement"

    preempt_seams.spawn.side_effect = spawn

    assert _preempt("hp-untrusted", live) == "replacement"
    assert "hp-untrusted" in codex_runtime._PROVIDER_CONTEXT_UNTRUSTED


def test_hard_preempt_refuses_a_borrowed_db_before_fencing(preempt_seams):
    live = _preempt_live("hp-db")

    with pytest.raises(
        RuntimeError, match="Codex async acceptance requires an owned DB connection"
    ):
        _preempt("hp-db", live, db=object())

    preempt_seams.quiesce.assert_not_called()
    preempt_seams.spawn.assert_not_called()
