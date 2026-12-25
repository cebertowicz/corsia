"""An app-server that Stop gave up on is tracked until its exit is confirmed."""

import asyncio
import os
import sys
import threading

import pytest

from subagents.codex_app_server import CodexAppServerSession
from tests.test_codex_process_family import assert_writer_released, cleanup, launch

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")

THREAD, TURN = "abandoned", "turn"


@pytest.fixture
def owned():
    """Register a session as the app-server that owns the thread's running turn."""
    from codex_runtime_fixtures import _reset_runtime
    from core.turn_core import TurnIdentity
    from subagents import codex_runtime
    from subagents import codex_runtime_state

    def own(session):
        codex_runtime._APP_SESSIONS[THREAD] = session
        codex_runtime._LIVE.put(THREAD, codex_runtime_state._LiveCodex(
            codex_thread_id="provider", session=session, parent_thread_id=None, name="codex",
            corsia_turn=TurnIdentity(TURN, 1),
        ))

    _reset_runtime()
    yield own
    _reset_runtime()


async def give_up():
    """What Stop does at its deadline, until the background stop it starts has ended."""
    from infra.background_tasks import background_tasks
    from subagents import codex_runtime
    from ws.stop_runtime import _abandon_stop_owners

    before = set(background_tasks)
    _abandon_stop_owners(THREAD, TURN, None)
    assert codex_runtime._LIVE.get(THREAD) is None
    assert THREAD not in codex_runtime._APP_SESSIONS
    await asyncio.wait(set(background_tasks) - before, timeout=30)


def refuse_kill(monkeypatch, session):
    def refuse(_signal):
        raise PermissionError("refused")

    monkeypatch.setattr(session._process_group, "send", refuse)


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_exit", [False, True])
async def test_abandoned_app_server_and_its_children_are_stopped(tmp_path, monkeypatch, owned, parent_exit):
    from subagents import codex_runtime_support

    session, lock, child = await launch(tmp_path, monkeypatch, parent_exit=parent_exit)
    try:
        owned(session)
        await give_up()
        assert_writer_released(lock)
        assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
async def test_shutdown_stops_an_abandoned_app_server_whose_kill_failed(tmp_path, monkeypatch, owned):
    from subagents import codex_runtime, codex_runtime_support

    session, lock, child = await launch(tmp_path, monkeypatch)
    try:
        owned(session)
        with monkeypatch.context() as refused:
            refuse_kill(refused, session)
            await give_up()
        assert list(codex_runtime_support._SET_ASIDE_SESSIONS.values()) == [(THREAD, session)]
        await codex_runtime.shutdown_all()
        assert_writer_released(lock)
        assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
async def test_shutdown_reports_an_abandoned_app_server_that_survives(tmp_path, monkeypatch, owned):
    from subagents import codex_runtime

    session, _lock, child = await launch(tmp_path, monkeypatch)
    try:
        owned(session)
        with monkeypatch.context() as refused:
            refuse_kill(refused, session)
            await give_up()
            with pytest.raises(RuntimeError, match=f"{THREAD}: a set-aside app-server survived shutdown"):
                await codex_runtime.shutdown_all()
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
@pytest.mark.parametrize("kill_refused", [False, True])
async def test_app_server_abandoned_while_starting_is_stopped_at_the_latest_at_shutdown(
    monkeypatch, owned, kill_refused,
):
    from subagents import codex_runtime, codex_runtime_support
    from subagents.codex_process import CodexProcessGroup

    before_spawn, spawn = threading.Event(), threading.Event()
    session = CodexAppServerSession(binary=sys.executable, task=None, control_only=True)

    def build_env():
        before_spawn.set()
        spawn.wait(30)
        return dict(os.environ)

    def refuse(_group, _signal):
        raise PermissionError("refused")

    monkeypatch.setattr(session, "build_env", build_env)
    monkeypatch.setattr(session, "build_cmd", lambda: [sys.executable, "-c", "import time; time.sleep(300)"])
    starting = asyncio.create_task(session.start())
    try:
        assert await asyncio.to_thread(before_spawn.wait, 30)
        owned(session)
        await give_up()
        assert list(codex_runtime_support._SET_ASIDE_SESSIONS.values()) == [(THREAD, session)]
        with monkeypatch.context() as patched:
            if kill_refused:
                patched.setattr(CodexProcessGroup, "send", refuse)
            spawn.set()
            with pytest.raises(PermissionError if kill_refused else RuntimeError):
                await starting
        assert (session.returncode is None) == kill_refused
        await codex_runtime.shutdown_all()
        assert session.returncode is not None
        assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
    finally:
        spawn.set()
        await asyncio.gather(starting, return_exceptions=True)
        await session.terminate()


@pytest.mark.asyncio
async def test_app_server_that_already_exited_is_not_tracked(tmp_path, monkeypatch, owned):
    from subagents import codex_runtime_retire, codex_runtime_support

    session, _lock, child = await launch(tmp_path, monkeypatch)
    try:
        await session.terminate()
        codex_runtime_retire.stop_abandoned_session(THREAD, session)
        assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
    finally:
        await cleanup(session, child)
