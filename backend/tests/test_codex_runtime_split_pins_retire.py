"""Pin Codex runtime retire and shutdown behaviour."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from codex_runtime_fixtures import _make_mock_app_session, _reset_runtime, _run


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


def _seed_live(thread_id: str, *, turn=None):
    from subagents import codex_runtime

    session = _make_mock_app_session(f"provider-{thread_id}")
    live = codex_runtime._LiveCodex(
        codex_thread_id=f"provider-{thread_id}",
        session=session,
        parent_thread_id=None,
        name="codex",
        corsia_turn=turn,
    )
    codex_runtime._LIVE.put(thread_id, live)
    codex_runtime._APP_SESSIONS[thread_id] = session
    codex_runtime._CODEX_THREADS[thread_id] = live.codex_thread_id
    return live, session


@pytest.fixture
def artifacts(monkeypatch):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    retired = MagicMock(return_value=False)
    monkeypatch.setattr(codex_runtime_retire, "_retire_registered_thread_artifacts", retired)
    return retired


# --- _retire_locked refusals -------------------------------------------------


def test_retire_refused_by_tool_drain_changes_nothing(monkeypatch, artifacts):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    live, session = _seed_live("rt-drain-refused")
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=False)
    )
    fenced = AsyncMock(return_value=True)
    monkeypatch.setattr(codex_runtime_retire, "_finish_fenced_live", fenced)

    result = _run(codex_runtime._retire_locked("rt-drain-refused"))

    assert result is False
    assert codex_runtime._LIVE.get("rt-drain-refused") is live
    assert codex_runtime._APP_SESSIONS["rt-drain-refused"] is session
    assert codex_runtime._CODEX_THREADS["rt-drain-refused"] == "provider-rt-drain-refused"
    session.terminate.assert_not_called()
    fenced.assert_not_called()
    artifacts.assert_not_called()


def test_retire_refused_when_proven_drain_cannot_fence_the_live(monkeypatch, artifacts):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    live, session = _seed_live("rt-fence-refused")
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=True)
    )
    fenced = AsyncMock(return_value=False)
    monkeypatch.setattr(codex_runtime_retire, "_finish_fenced_live", fenced)

    result = _run(codex_runtime._retire_locked("rt-fence-refused"))

    assert result is False
    assert fenced.await_args.args[:3] == ("rt-fence-refused", live, "retire_requested")
    assert codex_runtime._LIVE.get("rt-fence-refused") is live
    assert codex_runtime._APP_SESSIONS["rt-fence-refused"] is session
    assert codex_runtime._CODEX_THREADS["rt-fence-refused"] == "provider-rt-fence-refused"
    session.terminate.assert_not_called()
    artifacts.assert_not_called()


def test_retire_without_tool_surface_interrupts_active_turn_and_marks_context_untrusted(
    monkeypatch, artifacts
):
    from core.turn_core import TurnIdentity
    from subagents import codex_runtime
    from subagents import codex_runtime_retire
    import subagents.lifecycle as lifecycle

    live, _session = _seed_live("rt-no-surface", turn=TurnIdentity("turn-rt", 1))
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=None)
    )
    interrupted = AsyncMock(return_value=None)
    monkeypatch.setattr(codex_runtime_retire, "_finish_interrupted_turn", interrupted)
    monkeypatch.setattr(lifecycle, "terminate_and_pop", AsyncMock(return_value=True))
    assert live.provider_context_untrusted is False

    result = _run(codex_runtime._retire_locked("rt-no-surface"))

    assert result is True
    interrupted.assert_awaited_once()
    args = interrupted.await_args
    assert args.args[:3] == ("rt-no-surface", live, "retire_requested")
    assert args.kwargs == {"create_marker": False}
    assert live.provider_context_untrusted is True


def test_retire_without_tool_surface_and_no_active_turn_skips_interrupt(
    monkeypatch, artifacts
):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire
    import subagents.lifecycle as lifecycle

    live, _session = _seed_live("rt-idle-live", turn=None)
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=None)
    )
    interrupted = AsyncMock(return_value=None)
    monkeypatch.setattr(codex_runtime_retire, "_finish_interrupted_turn", interrupted)
    monkeypatch.setattr(lifecycle, "terminate_and_pop", AsyncMock(return_value=True))

    assert _run(codex_runtime._retire_locked("rt-idle-live")) is True

    interrupted.assert_not_called()
    assert live.provider_context_untrusted is True


def test_retire_refused_when_foreign_app_session_will_not_terminate(
    monkeypatch, artifacts
):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    foreign = _make_mock_app_session("foreign")
    codex_runtime._APP_SESSIONS["rt-stuck-idle"] = foreign
    codex_runtime._CODEX_THREADS["rt-stuck-idle"] = "provider-stuck"
    terminate = AsyncMock(return_value=False)
    monkeypatch.setattr(codex_runtime_retire, "_terminate_app_session", terminate)

    result = _run(codex_runtime._retire_locked("rt-stuck-idle"))

    assert result is False
    terminate.assert_awaited_once_with("rt-stuck-idle")
    assert codex_runtime._APP_SESSIONS["rt-stuck-idle"] is foreign
    assert codex_runtime._CODEX_THREADS["rt-stuck-idle"] == "provider-stuck"
    artifacts.assert_not_called()


def test_retire_refused_by_idle_app_session_leaves_live_registered(
    monkeypatch, artifacts
):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    live, session = _seed_live("rt-stuck-with-live")
    other = _make_mock_app_session("other")
    codex_runtime._APP_SESSIONS["rt-stuck-with-live"] = other
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        codex_runtime_retire, "_terminate_app_session", AsyncMock(return_value=False)
    )

    assert _run(codex_runtime._retire_locked("rt-stuck-with-live")) is False

    assert codex_runtime._LIVE.get("rt-stuck-with-live") is live
    assert codex_runtime._APP_SESSIONS["rt-stuck-with-live"] is other
    assert codex_runtime._CODEX_THREADS["rt-stuck-with-live"] == "provider-rt-stuck-with-live"
    session.terminate.assert_not_called()


# --- _retire_locked termination, removal and return value --------------------


def test_retire_of_unknown_thread_reports_nothing_changed(artifacts):
    from subagents import codex_runtime

    assert _run(codex_runtime._retire_locked("rt-unknown")) is False
    artifacts.assert_called_once()


def test_retire_reports_change_when_only_persisted_artifacts_were_retired(monkeypatch):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    monkeypatch.setattr(
        codex_runtime_retire,
        "_retire_registered_thread_artifacts",
        MagicMock(return_value=True),
    )

    assert _run(codex_runtime._retire_locked("rt-artifacts-only")) is True


def test_retire_terminates_the_live_and_removes_its_provider_handle_and_idle_session(
    monkeypatch, artifacts
):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    _live, session = _seed_live("rt-terminate")
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=None)
    )

    assert _run(codex_runtime._retire_locked("rt-terminate")) is True

    session.terminate.assert_awaited_once()
    assert "rt-terminate" not in codex_runtime._LIVE
    assert "rt-terminate" not in codex_runtime._CODEX_THREADS
    assert "rt-terminate" not in codex_runtime._APP_SESSIONS


def test_retire_with_keep_resume_handle_keeps_provider_thread_registration_while_stopping_the_process(
    monkeypatch, artifacts
):
    from subagents import codex_runtime
    from subagents import codex_runtime_retire

    live, session = _seed_live("rt-keep-resume")
    monkeypatch.setattr(
        codex_runtime_retire, "_quiesce_tool_turn", AsyncMock(return_value=None)
    )

    assert (
        _run(
            codex_runtime._retire_locked(
                "rt-keep-resume", keep_resume_handle=True
            )
        )
        is True
    )

    session.terminate.assert_awaited_once()
    assert "rt-keep-resume" not in codex_runtime._LIVE
    artifacts.assert_not_called()


# --- shutdown_all ------------------------------------------------------------


def _idle_session(thread_id: str, *, terminate=None):
    from subagents import codex_runtime

    session = _make_mock_app_session(f"provider-{thread_id}")
    if terminate is not None:
        session.terminate = terminate
    codex_runtime._APP_SESSIONS[thread_id] = session
    codex_runtime._CODEX_THREADS[thread_id] = f"provider-{thread_id}"
    return session


def test_shutdown_cancel_on_one_idle_session_still_cleans_the_next_then_reraises():
    from subagents import codex_runtime

    first = _idle_session("sd-cancel-a", terminate=AsyncMock(side_effect=asyncio.CancelledError()))
    second = _idle_session("sd-cancel-b")

    with pytest.raises(asyncio.CancelledError):
        _run(codex_runtime.shutdown_all())

    first.terminate.assert_awaited_once()
    second.terminate.assert_awaited_once()
    assert "sd-cancel-b" not in codex_runtime._APP_SESSIONS
    assert "sd-cancel-b" not in codex_runtime._CODEX_THREADS
    assert codex_runtime._APP_SESSIONS["sd-cancel-a"] is first


def test_shutdown_collects_idle_session_failure_and_reports_it_with_survivors():
    from subagents import codex_runtime

    failing = _idle_session("sd-fail-a", terminate=AsyncMock(side_effect=ValueError("boom")))
    healthy = _idle_session("sd-fail-b")

    with pytest.raises(RuntimeError) as raised:
        _run(codex_runtime.shutdown_all())

    message = str(raised.value)
    assert message.startswith("Codex shutdown incomplete: sd-fail-a: boom; ")
    assert (
        "surviving owners: live=(), app_sessions=('sd-fail-a',)" in message
    )
    healthy.terminate.assert_awaited_once()
    assert "sd-fail-b" not in codex_runtime._APP_SESSIONS
    assert codex_runtime._APP_SESSIONS["sd-fail-a"] is failing


def test_shutdown_cancel_wins_over_failure_when_both_happen_on_idle_sessions():
    from subagents import codex_runtime

    _idle_session("sd-both-a", terminate=AsyncMock(side_effect=ValueError("boom")))
    _idle_session("sd-both-b", terminate=AsyncMock(side_effect=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        _run(codex_runtime.shutdown_all())


def test_shutdown_does_not_visit_idle_sessions_added_after_its_snapshot():
    from subagents import codex_runtime

    late = _make_mock_app_session("late")

    async def terminate_and_add_late():
        codex_runtime._APP_SESSIONS["sd-late"] = late

    _idle_session("sd-first", terminate=AsyncMock(side_effect=terminate_and_add_late))

    with pytest.raises(RuntimeError, match="Codex shutdown incomplete") as raised:
        _run(codex_runtime.shutdown_all())

    late.terminate.assert_not_called()
    assert "app_sessions=('sd-late',)" in str(raised.value)
    assert "sd-first" not in codex_runtime._APP_SESSIONS
