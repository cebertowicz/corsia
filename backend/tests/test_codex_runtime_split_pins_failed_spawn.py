"""Pin Codex runtime failed-admission behaviour ahead of a module split."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from codex_runtime_fixtures import _make_mock_app_session, _reset_runtime, _run


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


# --- _finish_failed_app_server_spawn -----------------------------------------


def _failed_spawn_live(thread_id: str, *, unproven: bool = False, turn=None):
    from subagents import codex_runtime

    session = _make_mock_app_session(f"provider-{thread_id}")
    live = codex_runtime._LiveCodex(
        codex_thread_id=f"provider-{thread_id}",
        session=session,
        parent_thread_id=None,
        name="codex",
        corsia_turn=turn,
    )
    live.input_delivery_unproven = unproven
    codex_runtime._LIVE.put(thread_id, live)
    return live, session


@pytest.fixture
def failed_spawn_seams(monkeypatch):
    from subagents import codex_runtime

    calls: list[str] = []
    seams = SimpleNamespace(
        calls=calls,
        fence=AsyncMock(side_effect=lambda *a, **k: calls.append("fence") or True),
        release=MagicMock(side_effect=lambda *a, **k: calls.append("release")),
        end=AsyncMock(return_value=None),
        capture=MagicMock(),
        artifacts=MagicMock(return_value=False),
    )
    monkeypatch.setattr(codex_runtime, "_fence_exact_live", seams.fence)
    monkeypatch.setattr(codex_runtime, "_release_exact_live", seams.release)
    monkeypatch.setattr(codex_runtime, "_end_owned_turn", seams.end)
    monkeypatch.setattr(codex_runtime, "_capture_app_server_request", seams.capture)
    monkeypatch.setattr(
        codex_runtime, "_retire_registered_thread_artifacts", seams.artifacts
    )
    return seams


def _finish_failed(thread_id, live, session, exc, **overrides):
    from subagents import codex_runtime

    kwargs = dict(db=None, terminalize=True)
    kwargs.update(overrides)
    return _run(
        codex_runtime._finish_failed_app_server_spawn(
            thread_id, live, session, exc, MagicMock(), **kwargs
        )
    )


def test_failed_admission_that_cannot_fence_refuses_without_releasing(
    failed_spawn_seams,
):
    from subagents import codex_runtime

    live, session = _failed_spawn_live("fs-nofence")
    failed_spawn_seams.fence.side_effect = None
    failed_spawn_seams.fence.return_value = False
    cause = ValueError("start failed")

    with pytest.raises(
        RuntimeError, match="Codex failed admission could not fence its exact runtime"
    ) as raised:
        _finish_failed("fs-nofence", live, session, cause)

    assert raised.value.__cause__ is cause
    failed_spawn_seams.release.assert_not_called()
    failed_spawn_seams.end.assert_not_called()
    assert codex_runtime._LIVE.get("fs-nofence") is live


@pytest.mark.parametrize(
    ("exc", "outcome", "detail"),
    [
        (asyncio.CancelledError(), "cancelled", None),
        (ValueError("start failed"), "error", "start failed"),
    ],
    ids=["cancelled", "error"],
)
def test_failed_admission_settles_delivery_before_it_fences(
    failed_spawn_seams, exc, outcome, detail
):
    live, session = _failed_spawn_live("fs-order")
    order = failed_spawn_seams.calls

    async def settle(got_outcome, got_detail):
        order.append(("settle", got_outcome, got_detail))

    _finish_failed("fs-order", live, session, exc, settle_delivery_terminal=settle)

    assert order[:2] == [("settle", outcome, detail), "fence"]


def test_failed_admission_with_unproven_delivery_keeps_session_and_skips_release(
    failed_spawn_seams,
):
    from subagents import codex_runtime

    live, session = _failed_spawn_live("fs-unproven", unproven=True)

    _finish_failed("fs-unproven", live, session, ValueError("lost"))

    assert codex_runtime._APP_SESSIONS["fs-unproven"] is session
    failed_spawn_seams.capture.assert_called_once_with(live, session)
    failed_spawn_seams.fence.assert_not_called()
    failed_spawn_seams.release.assert_not_called()


def test_failed_admission_does_not_register_session_for_a_replaced_live(
    failed_spawn_seams,
):
    from subagents import codex_runtime

    live, session = _failed_spawn_live("fs-replaced", unproven=True)
    successor, _ = _failed_spawn_live("fs-replaced")
    assert codex_runtime._LIVE.get("fs-replaced") is successor

    _finish_failed("fs-replaced", live, session, ValueError("lost"))

    assert "fs-replaced" not in codex_runtime._APP_SESSIONS
    failed_spawn_seams.release.assert_not_called()


def test_failed_admission_ends_its_turn_deferred_with_the_input_rejected_source(
    failed_spawn_seams,
):
    from core.turn_core import TurnIdentity

    identity = TurnIdentity("turn-fs", 1)
    live, session = _failed_spawn_live("fs-source", turn=identity)

    _finish_failed("fs-source", live, session, ValueError("rejected"))

    end = failed_spawn_seams.end
    assert end.await_args.args[:4] == ("fs-source", live, identity, "error")
    assert end.await_args.kwargs["source"] == "codex-app-server:input-rejected"
    assert end.await_args.kwargs["error"] == "rejected"
    assert end.await_args.kwargs["defer_drive"] is True
    assert failed_spawn_seams.calls == ["fence", "release"]


def test_failed_admission_without_terminalize_releases_without_ending_a_turn(
    failed_spawn_seams,
):
    live, session = _failed_spawn_live("fs-noterm")

    _finish_failed("fs-noterm", live, session, ValueError("rejected"), terminalize=False)

    failed_spawn_seams.end.assert_not_called()
    assert failed_spawn_seams.calls == ["fence", "release"]
