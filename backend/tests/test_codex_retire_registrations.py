"""Which saved Codex registrations a retirement archives, with its lock held and after Stop abandons it.

Each route is held open inside its archive job. With the lock still held, the job archives every active
registration of the thread. Once Stop has abandoned the lock, a newer turn may have registered its own
provider thread, so the job archives only what was first registered before that moment.

The last three tests abandon the lock before the archive job, while the retirement is still waiting for
something else.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from codex_runtime_fixtures import (
    _admit_active_turn, _codex_target, _make_mock_app_session, _reset_runtime,
)
from shared_send_fixtures import _insert_thread
from vendor_account_fixtures import seed_signed_in_defaults

THREAD = "retire-registrations"
OLD_TURN = "turn-old"
# Only catches a hang; a loaded machine can take many seconds to admit the input.
_HANG_LIMIT_SECONDS = 60


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


@pytest.fixture
def held_job(monkeypatch):
    """Hold the real archive job open on its worker until released."""
    from subagents import codex_runtime_retire

    real = codex_runtime_retire._retire_registered_thread_artifacts
    held = SimpleNamespace(started=threading.Event(), release=threading.Event())

    def retire(*args, **kwargs):
        held.started.set()
        assert held.release.wait(_HANG_LIMIT_SECONDS), "the archive job was never released"
        return real(*args, **kwargs)

    monkeypatch.setattr(codex_runtime_retire, "_retire_registered_thread_artifacts", retire)
    yield held
    held.release.set()


def _seed(*provider_threads: str) -> None:
    from infra.database import get_db
    from registry.service import register_codex_thread
    from subagents import codex_runtime

    _insert_thread(THREAD, model="codex/gpt-5-codex", spawned_by=None)
    db = get_db()
    try:
        seed_signed_in_defaults(db)
        db.commit()
    finally:
        db.close()
    for provider_thread in provider_threads:
        register_codex_thread(THREAD, provider_thread)
        codex_runtime._CODEX_THREADS[THREAD] = provider_thread


def _active_registrations() -> set[str]:
    from infra.database import get_db

    db = get_db()
    try:
        return {row[0] for row in db.execute(
            "SELECT i.external_id FROM artifact_identities i "
            "JOIN artifact_registrations r ON r.artifact_id=i.id "
            "WHERE r.parent_thread_id=? AND i.integration='codex' AND i.state='active'", (THREAD,),
        )}
    finally:
        db.close()


async def _missing_rollout(monkeypatch) -> None:
    """A resumed start that Codex refuses because the rollout is gone."""
    from subagents import codex_runtime
    from subagents.codex_app_server_errors import CodexAppServerError

    session = _make_mock_app_session("provider-old")
    session.start = AsyncMock(side_effect=CodexAppServerError("no rollout found for thread id provider-old"))
    monkeypatch.setattr("subagents.codex_app_server.CodexAppServerSession", lambda *_a, **_k: session)
    monkeypatch.setattr("connections.models.get_connection", lambda *_a, **_k: {
        "status": "available", "config": {"binary": "codex", "app_server": True},
    })
    preadmitted = await asyncio.to_thread(
        _admit_active_turn, THREAD, turn_id=OLD_TURN, content="continue", settle_write=False,
    )
    with pytest.raises(CodexAppServerError, match="no rollout found"):
        await codex_runtime.feed_main(
            THREAD, "continue", target=_codex_target(), successor_turn_id=OLD_TURN,
            bind_input_turn=AsyncMock(), preadmitted_turn=preadmitted,
        )


async def _retire(_monkeypatch) -> None:
    from subagents import codex_runtime

    assert await codex_runtime.retire(THREAD) is True


async def _retire_if_current(_monkeypatch) -> None:
    from subagents import codex_runtime

    owner = codex_runtime.current_handle_fingerprint(THREAD)
    assert owner is not None
    assert await codex_runtime.retire_if_current(THREAD, expected_owner=owner) is True


async def _retire_saved_only(monkeypatch) -> None:
    """Retire a thread whose provider thread is only in the registry, as after a restart."""
    from subagents import codex_runtime

    codex_runtime._CODEX_THREADS.clear()
    await _retire(monkeypatch)


async def _retire_if_current_saved_only(_monkeypatch) -> None:
    from subagents import codex_runtime

    codex_runtime._CODEX_THREADS.clear()
    assert await codex_runtime.retire_if_current(THREAD, expected_owner=None) is True


async def _checkpoint_continuation(monkeypatch) -> None:
    """A same-turn continuation that starts a replacement provider thread."""
    from core.turn_core import TurnIdentity
    from llm.context_window import WindowFacts
    from registry.service import register_codex_thread
    from subagents import codex_runtime, codex_turn_transitions
    from subagents import codex_runtime_state
    from subagents import codex_turn_spawn
    from tests.test_checkpoint_codex_continuation import _checkpoint_tail_context

    identity = TurnIdentity(OLD_TURN, 1)
    target = SimpleNamespace(
        harness="codex", available=True, catalog_id="codex/luna", transport_model="gpt-5.6-luna",
        context_window=258_400, windows=WindowFacts(258_400, None), expected_reported_model="gpt-5.6-luna",
    )
    session = SimpleNamespace(
        binary="codex", working_dir="/tmp", project_id=None, effort="high", terminate=AsyncMock(),
    )
    live = codex_runtime_state._LiveCodex(
        codex_thread_id="provider-old", session=session, parent_thread_id=None, name="codex",
        catalog_model_id=target.catalog_id, corsia_turn=identity,
    )
    codex_runtime._LIVE.put(THREAD, live)
    codex_runtime._APP_SESSIONS[THREAD] = session

    async def start_provider(*_args, **_kwargs):
        codex_runtime._CODEX_THREADS[THREAD] = "provider-replacement"
        await asyncio.to_thread(register_codex_thread, THREAD, "provider-replacement")
        return identity

    monkeypatch.setattr(codex_turn_spawn, "_spawn_app_server_turn", start_provider)
    monkeypatch.setattr(codex_turn_spawn, "_spawn_binary", lambda binary, _db: binary)
    monkeypatch.setattr("llm.resolution.resolve_execution_target", lambda _model, **_k: target)
    lock = codex_runtime._LIVE.lock(THREAD)
    async with lock:
        assert await codex_turn_transitions.resume_same_turn_after_checkpoint_locked(
            THREAD, live, _checkpoint_tail_context(THREAD, target, "continue"),
            current_user_text="continue", held_lock=lock,
        ) == identity


ROUTES = {
    "missing_rollout": _missing_rollout,
    "retire": _retire,
    "retire_saved_only": _retire_saved_only,
    "retire_if_current": _retire_if_current,
    "retire_if_current_saved_only": _retire_if_current_saved_only,
    "checkpoint_continuation": _checkpoint_continuation,
}


async def _start(route: str, monkeypatch, held_job) -> asyncio.Task:
    task = asyncio.create_task(ROUTES[route](monkeypatch))
    started = asyncio.create_task(asyncio.to_thread(held_job.started.wait, _HANG_LIMIT_SECONDS))
    await asyncio.wait({task, started}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        held_job.started.set()
        await task
    assert await started, "the route never reached its archive job"
    return task


async def _resumable_after_restart() -> str | None:
    """The provider thread a restarted backend would resume."""
    from subagents import codex_runtime

    codex_runtime._CODEX_THREADS.clear()
    await codex_runtime.has_thread_id(THREAD)
    return codex_runtime._CODEX_THREADS.get(THREAD)


async def _abandon_and_register_a_newer_turn() -> None:
    """Stop abandons the lock; a newer turn registers its provider thread and its process exits."""
    from registry.service import register_codex_thread
    from subagents import codex_runtime

    codex_runtime._LIVE.abandon(THREAD, OLD_TURN)
    async with asyncio.timeout(_HANG_LIMIT_SECONDS):
        async with codex_runtime._LIVE.lock(THREAD):
            codex_runtime._CODEX_THREADS[THREAD] = "provider-newer"
            await asyncio.to_thread(register_codex_thread, THREAD, "provider-newer")


@pytest.mark.parametrize("route", ROUTES)
async def test_abandoned_retirement_keeps_a_newer_turns_registration(
    isolated_db, monkeypatch, held_job, route,
):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed, "provider-older", "provider-old")
    task = await _start(route, monkeypatch, held_job)

    await _abandon_and_register_a_newer_turn()
    held_job.release.set()
    await asyncio.gather(task, return_exceptions=True)

    assert _active_registrations() - {"provider-replacement"} == {"provider-newer"}
    assert codex_runtime._CODEX_THREADS[THREAD] == "provider-newer"
    assert await _resumable_after_restart() == "provider-newer"


@pytest.mark.parametrize("route", ROUTES)
async def test_abandoned_retirement_with_no_newer_turn_archives_every_earlier_registration(
    isolated_db, monkeypatch, held_job, route,
):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed, "provider-older", "provider-old")
    task = await _start(route, monkeypatch, held_job)

    codex_runtime._LIVE.abandon(THREAD, OLD_TURN)
    held_job.release.set()
    await asyncio.gather(task, return_exceptions=True)

    kept = "provider-replacement" if route == "checkpoint_continuation" else None
    assert _active_registrations() == ({kept} if kept else set())
    assert await _resumable_after_restart() == kept


async def test_abandoned_retirement_archives_its_own_provider_thread_when_a_newer_turn_resumed_it(
    isolated_db, monkeypatch, held_job,
):
    """Resuming the retired context does not make it new: a restart must not pick it up again."""
    from registry.service import register_codex_thread
    from subagents import codex_runtime

    await asyncio.to_thread(_seed, "provider-old")
    task = await _start("retire", monkeypatch, held_job)

    codex_runtime._LIVE.abandon(THREAD, OLD_TURN)
    await asyncio.to_thread(register_codex_thread, THREAD, "provider-old")
    held_job.release.set()
    await task

    assert _active_registrations() == set()
    assert await _resumable_after_restart() is None


def test_the_archive_query_reads_only_the_threads_own_registrations(isolated_db):
    from infra.database import get_db
    from subagents import codex_runtime_retire

    _seed("provider-old")
    db = get_db()
    statements: list[str] = []
    try:
        db.set_trace_callback(statements.append)
        codex_runtime_retire._retire_registered_thread_artifacts(THREAD, db=db)
        db.set_trace_callback(None)
        query = next(s for s in statements if s.startswith("SELECT i.id,i.external_id"))
        plan = [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {query}")]
    finally:
        db.close()
    assert plan[0].startswith("SEARCH r USING") and "parent_thread_id=?" in plan[0], plan
    assert plan[1].startswith("SEARCH i USING") and "id=?" in plan[1], plan


@pytest.mark.parametrize("route", ROUTES)
async def test_retirement_under_its_lock_archives_every_active_registration(
    isolated_db, monkeypatch, held_job, route,
):
    await asyncio.to_thread(_seed, "provider-older", "provider-old")
    task = await _start(route, monkeypatch, held_job)
    held_job.release.set()
    await task

    kept = "provider-replacement" if route == "checkpoint_continuation" else None
    assert _active_registrations() == ({kept} if kept else set())
    assert await _resumable_after_restart() == kept


async def test_lock_abandoned_while_context_is_prepared_retires_nothing(isolated_db, monkeypatch):
    from subagents import codex_runtime
    from subagents.live_registry import StaleTransition

    await asyncio.to_thread(_seed, "provider-old")

    async def resolve(*_args, **_kwargs):
        await _abandon_and_register_a_newer_turn()
        return None, SimpleNamespace(delivery_mode="cold")

    monkeypatch.setattr(codex_runtime, "_resolve_prepared_codex_context", resolve)
    lock = codex_runtime._LIVE.lock(THREAD)
    with pytest.raises(StaleTransition):
        async with lock:
            await codex_runtime._prepare_dispatch_context(
                THREAD, "continue", catalog_model_id="codex/luna", prepared_context=None,
                refresh_prepared_context=None, broadcast=None, db=None, held_lock=lock,
            )

    assert "provider-newer" in _active_registrations()
    assert codex_runtime._CODEX_THREADS[THREAD] == "provider-newer"
    assert await _resumable_after_restart() == "provider-newer"


async def test_lock_abandoned_while_the_old_process_terminates_keeps_the_newer_id(isolated_db):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed, "provider-old")
    codex_runtime._APP_SESSIONS[THREAD] = SimpleNamespace(
        codex_thread_id="provider-old", terminate=_abandon_and_register_a_newer_turn,
    )
    assert await codex_runtime.retire(THREAD) is True

    assert _active_registrations() == {"provider-newer"}
    assert codex_runtime._CODEX_THREADS[THREAD] == "provider-newer"
    assert await _resumable_after_restart() == "provider-newer"


async def test_lock_abandoned_while_a_failed_start_is_fenced_keeps_the_newer_id(isolated_db, monkeypatch):
    from subagents import codex_runtime
    from subagents import codex_live_fence
    from subagents import codex_turn_spawn

    await asyncio.to_thread(_seed, "provider-old")
    real_fence = codex_live_fence._fence_exact_live

    async def fence(*args, **kwargs):
        fenced = await real_fence(*args, **kwargs)
        await _abandon_and_register_a_newer_turn()
        return fenced

    monkeypatch.setattr(codex_turn_spawn, "_fence_exact_live", fence)
    await _missing_rollout(monkeypatch)

    assert _active_registrations() == {"provider-newer"}
    assert codex_runtime._CODEX_THREADS[THREAD] == "provider-newer"
    assert await _resumable_after_restart() == "provider-newer"
