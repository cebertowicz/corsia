"""Pin Codex runtime failed-admission behaviour."""

from __future__ import annotations

import asyncio
import threading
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
    from subagents import codex_runtime_state

    session = _make_mock_app_session(f"provider-{thread_id}")
    live = codex_runtime_state._LiveCodex(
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
    from subagents import codex_turn_spawn

    calls: list[str] = []
    seams = SimpleNamespace(
        calls=calls,
        fence=AsyncMock(side_effect=lambda *a, **k: calls.append("fence") or True),
        release=MagicMock(side_effect=lambda *a, **k: calls.append("release")),
        end=AsyncMock(return_value=None),
        capture=MagicMock(),
    )
    monkeypatch.setattr(codex_turn_spawn, "_fence_exact_live", seams.fence)
    monkeypatch.setattr(codex_turn_spawn, "_release_exact_live", seams.release)
    monkeypatch.setattr(codex_turn_spawn, "_end_owned_turn", seams.end)
    monkeypatch.setattr(codex_turn_spawn, "_capture_app_server_request", seams.capture)
    return seams


async def _finish_failed_under_lock(thread_id, live, session, exc, **kwargs):
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    lock = codex_runtime._LIVE.lock(thread_id)
    async with lock:
        return await codex_turn_spawn._finish_failed_app_server_spawn(
            thread_id, live, session, exc, MagicMock(), held_lock=lock, **kwargs
        )


def _finish_failed(thread_id, live, session, exc, **overrides):
    kwargs = dict(db=None, terminalize=True)
    kwargs.update(overrides)
    return _run(_finish_failed_under_lock(thread_id, live, session, exc, **kwargs))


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


# --- a provider thread that Codex can no longer resume ------------------------


def _missing_rollout():
    from subagents.codex_app_server_errors import CodexAppServerError

    return CodexAppServerError("no rollout found for thread id")


@pytest.fixture
def held_retirement(monkeypatch):
    """Hold the real artifact retirement open on its worker until released."""
    from subagents import codex_runtime_retire

    real = codex_runtime_retire._retire_registered_thread_artifacts
    held = SimpleNamespace(started=threading.Event(), release=threading.Event())

    def retire(*args, **kwargs):
        held.started.set()
        assert held.release.wait(10), "retirement was never released"
        return real(*args, **kwargs)

    monkeypatch.setattr(
        codex_runtime_retire, "_retire_registered_thread_artifacts", retire
    )
    yield held
    held.release.set()


def _register_provider_thread(live) -> str:
    from infra.database import get_db
    from subagents import codex_runtime
    from tests.registry_helpers import make_thread, seed_artifact

    db = get_db()
    try:
        owner = make_thread(db)
        seed_artifact(
            db, artifact_id="old", integration="codex", type="thread",
            external_id=live.codex_thread_id, parent_thread_id=owner,
        )
        db.commit()
    finally:
        db.close()
    codex_runtime._LIVE.put(owner, live)
    codex_runtime._CODEX_THREADS[owner] = live.codex_thread_id
    return owner


async def _start_missing_rollout_failure(owner, live, session, held, *, terminalize):
    task = asyncio.create_task(
        _finish_failed_under_lock(
            owner, live, session, _missing_rollout(), db=None, terminalize=terminalize,
        )
    )
    assert await asyncio.to_thread(held.started.wait, 10)
    return task


async def test_missing_rollout_is_forgotten_after_a_lookup_restores_it(
    isolated_db, monkeypatch, failed_spawn_seams, held_retirement,
):
    from infra.db_loop_guard import LOOP_WRITE_STRICT_ENV
    from subagents import codex_runtime

    live, session = _failed_spawn_live("fs-restored")
    owner = _register_provider_thread(live)
    monkeypatch.setenv(LOOP_WRITE_STRICT_ENV, "1")

    task = await _start_missing_rollout_failure(
        owner, live, session, held_retirement, terminalize=False
    )
    assert await codex_runtime.has_thread_id(owner) is True
    assert codex_runtime._CODEX_THREADS[owner] == live.codex_thread_id
    held_retirement.release.set()
    await task

    assert owner not in codex_runtime._CODEX_THREADS
    assert await codex_runtime.has_thread_id(owner) is False


async def test_missing_rollout_keeps_a_newer_provider_thread(
    isolated_db, failed_spawn_seams, held_retirement,
):
    from subagents import codex_runtime

    live, session = _failed_spawn_live("fs-newer")
    owner = _register_provider_thread(live)

    task = await _start_missing_rollout_failure(
        owner, live, session, held_retirement, terminalize=False
    )
    codex_runtime._CODEX_THREADS[owner] = "provider-newer"
    held_retirement.release.set()
    await task

    assert codex_runtime._CODEX_THREADS[owner] == "provider-newer"


async def test_cancelled_missing_rollout_still_carries_the_committed_settlement(
    isolated_db, failed_spawn_seams, held_retirement,
):
    from core.turn_core import TerminalSettlement, TurnIdentity, TurnTerminalResult
    from subagents import codex_runtime
    from subagents.codex_runtime_terminal import CommittedTerminalFailure

    settlement = TerminalSettlement(TurnTerminalResult.APPLIED, "fs-cancelled")
    failed_spawn_seams.end.return_value = settlement
    live, session = _failed_spawn_live("fs-cancelled", turn=TurnIdentity("turn-fs", 1))
    owner = _register_provider_thread(live)

    task = await _start_missing_rollout_failure(
        owner, live, session, held_retirement, terminalize=True
    )
    assert await codex_runtime.has_thread_id(owner) is True
    task.cancel()
    await asyncio.sleep(0)
    held_retirement.release.set()
    with pytest.raises(CommittedTerminalFailure) as raised:
        await task

    assert raised.value.settlement is settlement
    assert isinstance(raised.value.publication_error, asyncio.CancelledError)
    assert owner not in codex_runtime._CODEX_THREADS


async def test_missing_rollout_uses_the_callers_connection_on_its_own_thread(
    monkeypatch, failed_spawn_seams,
):
    from subagents import codex_runtime_retire

    live, session = _failed_spawn_live("fs-owned-db")
    owned = MagicMock()
    calls = []
    monkeypatch.setattr(
        codex_runtime_retire, "_retire_registered_thread_artifacts",
        lambda thread_id, db, **_kwargs: calls.append((thread_id, db, threading.get_ident())),
    )

    await _finish_failed_under_lock(
        "fs-owned-db", live, session, _missing_rollout(), db=owned, terminalize=False,
    )

    assert calls == [("fs-owned-db", owned, threading.get_ident())]
