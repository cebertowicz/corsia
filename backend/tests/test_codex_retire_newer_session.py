"""Which stored Codex app-server a retirement stops, and which one the next turn may reuse meanwhile.

Under its lock, a retirement stops whatever app-server the thread has stored. Once Stop has abandoned the
lock, a newer turn may have stored its own and finished, leaving it warm for the turn after it. The
retirement then stops only the app-server that it owned when it began. A turn that starts while that
app-server is still being stopped, or whose stop failed, gets a new one. The old one stays tracked until its
exit is confirmed, so shutdown stops it again and reports it if it survives.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from codex_runtime_fixtures import _admit_active_turn, _codex_target, _make_mock_app_session, _reset_runtime
from shared_send_fixtures import _insert_thread
from vendor_account_fixtures import seed_signed_in_defaults

THREAD = "retire-newer-session"
OLD_TURN = "turn-old"
# Only catches a hang.
_HANG_LIMIT_SECONDS = 60


@pytest.fixture(autouse=True)
def _clean_runtime():
    _reset_runtime()
    yield
    _reset_runtime()


@pytest.fixture(autouse=True)
def _current_login(monkeypatch):
    """The stand-in sessions hold no account receipt, so answer the login check for them."""
    from subagents import vendor_write_admission

    monkeypatch.setattr(vendor_write_admission, "session_login_stale", lambda _session, *, db: False)


def _seed() -> None:
    from infra.database import get_db
    from registry.service import register_codex_thread

    _insert_thread(THREAD, model="codex/gpt-5-codex", spawned_by=None)
    db = get_db()
    try:
        seed_signed_in_defaults(db)
        db.commit()
    finally:
        db.close()
    register_codex_thread(THREAD, "provider-old")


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


def _store_idle(provider: str):
    from subagents import codex_runtime

    session = _make_mock_app_session(provider)
    codex_runtime._APP_SESSIONS[THREAD] = session
    codex_runtime._CODEX_THREADS[THREAD] = provider
    return session


def _run(provider: str, turn: str, epoch: int):
    from core.turn_core import TurnIdentity
    from subagents import codex_runtime
    from subagents import codex_runtime_state

    session = _store_idle(provider)
    session.wait_dynamic_tool_requests_idle = AsyncMock()
    live = codex_runtime_state._LiveCodex(
        codex_thread_id=provider, session=session, parent_thread_id=None, name="codex",
        corsia_turn=TurnIdentity(turn, epoch),
    )
    codex_runtime._LIVE.put(THREAD, live)
    return live, session


async def _abandon_and_finish_a_newer_turn():
    """Stop abandons the lock; a newer turn starts its own app-server, finishes and leaves it warm."""
    from registry.service import register_codex_thread
    from subagents import codex_runtime, codex_runtime_state, codex_turn_transitions

    codex_turn_transitions.abandon_stalled_stop(THREAD, OLD_TURN)
    async with asyncio.timeout(_HANG_LIMIT_SECONDS):
        async with codex_runtime._LIVE.lock(THREAD):
            live, session = _run("provider-newer", "turn-newer", 2)
            await asyncio.to_thread(register_codex_thread, THREAD, "provider-newer")
            codex_runtime_state.finalize_live(THREAD, live)
    return session


async def _session_the_next_turn_reuses():
    from subagents import codex_runtime, codex_runtime_spawn

    async with codex_runtime._LIVE.lock(THREAD):
        return await codex_runtime_spawn.reusable_app_session(THREAD)


@pytest.mark.parametrize("waiting_in", ["wait_dynamic_tool_requests_idle", "interrupt", "terminate"])
async def test_abandoned_retirement_of_a_running_turn_leaves_the_newer_session(isolated_db, waiting_in):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed)
    await asyncio.to_thread(
        _admit_active_turn, THREAD, turn_id=OLD_TURN, content="continue", settle_write=False,
    )
    _live, old = _run("provider-old", OLD_TURN, 1)
    newer = []

    async def abandoned(*_args, **_kwargs):
        if not newer:
            newer.append(await _abandon_and_finish_a_newer_turn())
        return True

    setattr(old, waiting_in, AsyncMock(side_effect=abandoned))
    await asyncio.gather(codex_runtime.retire(THREAD), return_exceptions=True)

    assert newer, "the retirement never reached the wait"
    newer[0].terminate.assert_not_awaited()
    assert await _session_the_next_turn_reuses() is newer[0]
    assert "provider-newer" in _active_registrations()


async def test_retirement_abandoned_while_its_idle_session_stops_still_cleans_up(isolated_db):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    newer = []

    async def abandoned():
        newer.append(await _abandon_and_finish_a_newer_turn())

    old.terminate = AsyncMock(side_effect=abandoned)
    assert await codex_runtime.retire(THREAD) is True

    old.terminate.assert_awaited_once()
    newer[0].terminate.assert_not_awaited()
    assert await _session_the_next_turn_reuses() is newer[0]
    assert _active_registrations() == {"provider-newer"}


async def test_abandoned_login_check_leaves_the_newer_session(isolated_db, monkeypatch):
    from subagents import codex_runtime, codex_runtime_spawn, vendor_write_admission

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    checking, answer = threading.Event(), threading.Event()

    def stale(session, *, db):
        if session is not old:
            return False
        checking.set()
        assert answer.wait(_HANG_LIMIT_SECONDS), "the login check was never answered"
        return True

    monkeypatch.setattr(vendor_write_admission, "session_login_stale", stale)

    async def starting_turn():
        async with codex_runtime._LIVE.lock(THREAD):
            await codex_runtime_spawn.reusable_app_session(THREAD)

    start = asyncio.create_task(starting_turn())
    try:
        assert await asyncio.to_thread(checking.wait, _HANG_LIMIT_SECONDS)
        newer = await _abandon_and_finish_a_newer_turn()
    finally:
        answer.set()
        await asyncio.gather(start, return_exceptions=True)

    newer.terminate.assert_not_awaited()
    assert await _session_the_next_turn_reuses() is newer


@pytest.mark.parametrize("abandoned", [True, False])
async def test_compacted_context_mark_is_cleared_only_under_the_lock(isolated_db, abandoned):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    codex_runtime._PROVIDER_CONTEXT_UNTRUSTED.add(THREAD)

    async def stop():
        if abandoned:
            await _abandon_and_finish_a_newer_turn()
            codex_runtime._PROVIDER_CONTEXT_UNTRUSTED.add(THREAD)  # The newer turn compacted too.

    old.terminate = AsyncMock(side_effect=stop)
    await asyncio.gather(codex_runtime._retire_compacted_provider_context(
        THREAD, codex_runtime._LIVE.lock(THREAD), db=None, broadcast=AsyncMock(),
    ), return_exceptions=True)

    old.terminate.assert_awaited_once()
    assert (THREAD in codex_runtime._PROVIDER_CONTEXT_UNTRUSTED) is abandoned


async def test_retirement_under_its_lock_stops_the_stored_session(isolated_db):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    assert await codex_runtime.retire(THREAD) is True

    old.terminate.assert_awaited_once()
    assert THREAD not in codex_runtime._APP_SESSIONS
    assert _active_registrations() == set()


async def test_retirement_under_its_lock_is_refused_when_the_stored_session_changes(isolated_db):
    from subagents import codex_runtime

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    old.terminate = AsyncMock(side_effect=lambda: _store_idle("provider-other"))
    assert await codex_runtime.retire(THREAD) is False

    assert codex_runtime._APP_SESSIONS[THREAD].codex_thread_id == "provider-other"
    assert _active_registrations() == {"provider-old"}


def _hold_terminate(session):
    """Begin stopping the session as its real class does, then wait to be told that its process exited."""
    stopping, exited = asyncio.Event(), asyncio.Event()

    async def terminate():
        session.closing = True
        stopping.set()
        await exited.wait()

    session.terminate = AsyncMock(side_effect=terminate)
    return stopping, exited


# What stops the stored app-server, except the last: there retire() stops it, and the next turn needs a cold start.
STOPPED_BY = ["retire", "compacted_context", "stale_login", "retire_then_cold_start"]


async def _stop_the_stored_session(route: str, monkeypatch, old) -> None:
    from subagents import codex_runtime, vendor_write_admission

    if route == "compacted_context":
        codex_runtime._PROVIDER_CONTEXT_UNTRUSTED.add(THREAD)
        await codex_runtime._retire_compacted_provider_context(
            THREAD, codex_runtime._LIVE.lock(THREAD), db=None, broadcast=AsyncMock(),
        )
    elif route == "stale_login":
        monkeypatch.setattr(vendor_write_admission, "session_login_stale", lambda session, *, db: session is old)
        await _session_the_next_turn_reuses()
    else:
        await codex_runtime.retire(THREAD)


async def _run_the_next_turn(route: str, monkeypatch):
    """Send the next input through the real entry point; return the app-server that the turn stored."""
    from subagents import codex_runtime

    started = []

    def start(*_args, **_kwargs):
        started.append(_make_mock_app_session("provider-newer"))
        return started[-1]

    monkeypatch.setattr("subagents.codex_app_server.CodexAppServerSession", start)
    monkeypatch.setattr("connections.models.get_connection", lambda *_a, **_k: {
        "status": "available", "config": {"binary": "codex", "app_server": True},
    })
    if route == "retire_then_cold_start":
        monkeypatch.setattr(codex_runtime, "_resolve_prepared_codex_context", AsyncMock(
            return_value=(None, SimpleNamespace(delivery_mode="cold")),
        ))
    identity = await asyncio.to_thread(
        _admit_active_turn, THREAD, turn_id="turn-newer", content="continue", settle_write=False,
    )
    async with asyncio.timeout(_HANG_LIMIT_SECONDS):
        assert await codex_runtime.feed_main(
            THREAD, "continue", target=_codex_target(), successor_turn_id="turn-newer",
            bind_input_turn=AsyncMock(), preadmitted_turn=identity,
        ) == identity
    [newer] = started
    assert codex_runtime._APP_SESSIONS[THREAD] is newer
    return newer


@pytest.mark.parametrize("route", STOPPED_BY)
async def test_turn_starting_while_the_stored_session_is_stopping_gets_a_new_one(isolated_db, monkeypatch, route):
    from subagents import codex_runtime, codex_runtime_state, codex_runtime_support, codex_turn_transitions

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")
    stopping, exited = _hold_terminate(old)
    stopped = asyncio.create_task(_stop_the_stored_session(route, monkeypatch, old))
    try:
        async with asyncio.timeout(_HANG_LIMIT_SECONDS):
            await stopping.wait()
        codex_turn_transitions.abandon_stalled_stop(THREAD, OLD_TURN)
        newer = await _run_the_next_turn(route, monkeypatch)
        assert list(codex_runtime_support._SET_ASIDE_SESSIONS.values()) == [(THREAD, old)]
    finally:
        exited.set()
        await asyncio.gather(stopped, return_exceptions=True)

    old.terminate.assert_awaited_once()
    assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
    codex_runtime_state.finalize_live(THREAD, codex_runtime._LIVE.get(THREAD))
    assert await _session_the_next_turn_reuses() is newer
    newer.terminate.assert_not_awaited()


@pytest.mark.parametrize("route", STOPPED_BY)
@pytest.mark.parametrize("returncode", [None, -9], ids=["running", "only_its_children_left"])
@pytest.mark.parametrize("survives", [False, True])
async def test_session_whose_stop_failed_is_replaced_and_stopped_again_at_shutdown(
    isolated_db, monkeypatch, route, returncode, survives,
):
    from subagents import codex_runtime, codex_runtime_support

    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")

    async def terminate():
        old.closing, old.returncode = True, returncode
        if survives or old.terminate.await_count == 1:
            raise TimeoutError("the process did not exit")

    old.terminate = AsyncMock(side_effect=terminate)
    with pytest.raises(TimeoutError):
        await _stop_the_stored_session(route, monkeypatch, old)
    newer = await _run_the_next_turn(route, monkeypatch)
    old.terminate.assert_awaited_once()

    if survives:
        with pytest.raises(RuntimeError, match=f"{THREAD}: a set-aside app-server survived shutdown"):
            await codex_runtime.shutdown_all()
    else:
        await codex_runtime.shutdown_all()

    assert old.terminate.await_count == 2
    newer.terminate.assert_awaited_once()
    assert codex_runtime._APP_SESSIONS == {}
    assert [session for _, session in codex_runtime_support._SET_ASIDE_SESSIONS.values()] == [old] * survives


async def test_cancelled_shutdown_still_stops_every_session_that_was_set_aside():
    from subagents import codex_runtime, codex_runtime_support

    held, other = (_make_mock_app_session(name) for name in ("provider-held", "provider-other"))
    for thread_id, session in ((THREAD, held), ("retire-other-thread", other)):
        session.closing = True
        codex_runtime._APP_SESSIONS[thread_id] = session
        assert codex_runtime_support.set_aside_closing_session(thread_id) is True
    stopping, _never_exits = _hold_terminate(held)

    shutdown = asyncio.create_task(codex_runtime.shutdown_all())
    async with asyncio.timeout(_HANG_LIMIT_SECONDS):
        await stopping.wait()
        shutdown.cancel()
        with pytest.raises(asyncio.CancelledError):
            await shutdown

    other.terminate.assert_awaited_once()
    assert list(codex_runtime_support._SET_ASIDE_SESSIONS.values()) == [(THREAD, held)]


async def test_session_that_a_running_turn_still_owns_is_not_set_aside(isolated_db):
    from subagents import codex_runtime, codex_runtime_support

    _live, session = _run("provider-old", OLD_TURN, 1)
    session.closing = True

    assert codex_runtime_support.set_aside_closing_session(THREAD) is False
    assert codex_runtime._APP_SESSIONS[THREAD] is session


async def test_stored_session_that_is_not_stopping_is_reused(isolated_db):
    await asyncio.to_thread(_seed)
    old = _store_idle("provider-old")

    assert await _session_the_next_turn_reuses() is old
    old.terminate.assert_not_awaited()
