"""Real launcher/native-child boundaries must not retain a provider writer."""

import asyncio
import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest

from subagents.codex_app_server import CodexAppServerSession

fcntl = pytest.importorskip("fcntl")

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")

CHILD = '''
import fcntl, os, signal, sys, time
from pathlib import Path
lock = open(sys.argv[1], "w")
fcntl.flock(lock, fcntl.LOCK_EX)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
# Publish atomically: waiters poll exists(), and write_text creates the file empty first.
Path(sys.argv[2] + ".tmp").write_text(str(os.getpid()))
os.replace(sys.argv[2] + ".tmp", sys.argv[2])
if sys.argv[3] == "closed":
    for fd in (0, 1, 2):
        os.close(fd)
while True:
    time.sleep(1)
'''
LAUNCHER = '''
import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, "-c", sys.argv[1], *sys.argv[2:5]])
while not Path(sys.argv[3]).exists():
    time.sleep(.01)
if sys.argv[5] == "exit":
    sys.exit(0)
while True:
    time.sleep(1)
'''


async def launch(tmp_path, monkeypatch, *, parent_exit=False, closed_stdio=False, on_exit=None):
    lock, ready = tmp_path / "writer.lock", tmp_path / "ready"
    session = CodexAppServerSession(binary=sys.executable, task=None, control_only=True, on_exit=on_exit)
    monkeypatch.setattr(session, "build_env", lambda: dict(os.environ))
    monkeypatch.setattr(session, "build_cmd", lambda: [
        sys.executable, "-c", LAUNCHER, CHILD, str(lock), str(ready),
        "closed" if closed_stdio else "open", "exit" if parent_exit else "stay",
    ])

    async def initialize():
        async with asyncio.timeout(3):
            while not ready.exists():
                await asyncio.sleep(.01)
            if parent_exit:
                while session._proc.returncode is None:
                    await asyncio.sleep(.01)

    monkeypatch.setattr(session, "_initialize", initialize)
    await session.start()
    return session, lock, int(ready.read_text())


def assert_writer_released(path):
    with path.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


async def cleanup(session, child):
    # Fail-first cleanup is PID-bound to this test's known child, never a group.
    try:
        os.kill(child, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await session.terminate(timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_exit,closed_stdio", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("method", ["close", "terminate"])
async def test_teardown_releases_native_writer(tmp_path, monkeypatch, parent_exit, closed_stdio, method):
    session, lock, child = await launch(
        tmp_path, monkeypatch, parent_exit=parent_exit, closed_stdio=closed_stdio,
    )
    def forbidden_enumeration():
        raise PermissionError("protected host does not allow enumeration")
    monkeypatch.setattr("psutil.process_iter", forbidden_enumeration)
    try:
        await getattr(session, method)(timeout=.2)
        assert_writer_released(lock)
        await session.terminate(timeout=.2)  # Idempotent after group disappears.
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["reader", "receipt"])
async def test_fatal_failure_releases_writer_and_preserves_sibling(tmp_path, monkeypatch, failure):
    from subagents.codex_app_server_reader import _handle_reader_crash
    import logging

    sibling_dir = tmp_path / "sibling"
    sibling_dir.mkdir()
    session, lock, child = await launch(tmp_path, monkeypatch)
    sibling, sibling_lock, sibling_child = await launch(sibling_dir, monkeypatch)
    exits = []

    async def on_exit(code, error):
        exits.append((code, error))

    session._on_exit = on_exit
    try:
        if failure == "reader":
            _handle_reader_crash(session, RuntimeError("fixture failure"), logging.getLogger(__name__))
        else:
            from subagents.codex_tool_requests import ToolRequests
            session._tool_requests = ToolRequests(session)
            # A missing current receipt cursor is a real fatal callback path.
            await session._tool_requests._execute({"params": {}})
        await asyncio.wait_for(asyncio.shield(session._reader), 1)
        assert_writer_released(lock)
        assert not session._closing
        assert len(exits) == 1
        with pytest.raises(BlockingIOError):
            assert_writer_released(sibling_lock)
        assert sibling._proc.returncode is None
    finally:
        await cleanup(session, child)
        await cleanup(sibling, sibling_child)


@pytest.fixture
def other_process():
    """A process that leads its own group and isn't Codex's."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True,
    )
    yield process
    process.kill()
    process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [-5, 5])
@pytest.mark.parametrize("parent_exit", [False, True])
async def test_teardown_is_unaffected_by_a_clock_change(tmp_path, monkeypatch, seconds, parent_exit):
    session, lock, child = await launch(tmp_path, monkeypatch, parent_exit=parent_exit)
    before = psutil.Process(child).create_time()
    boot_time = psutil._psplatform.boot_time
    monkeypatch.setattr(psutil._psplatform, "boot_time", lambda: boot_time() + seconds)
    try:
        assert abs(psutil.Process(child).create_time() - before) > 1  # psutil sees the change.
        await session.terminate(timeout=1)
        assert session._process_group.released
        assert_writer_released(lock)
    finally:
        await cleanup(session, child)


@pytest.mark.parametrize("bound", [True, False])
@pytest.mark.parametrize("ask", ["send", "_alive"])
def test_reused_group_leader_is_never_signalled(monkeypatch, other_process, bound, ask):
    from subagents.codex_process import CodexProcessGroup

    gone = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, start_new_session=True)
    if bound:
        owned = CodexProcessGroup(gone.pid)
    gone.communicate(b"\n")
    if not bound:  # It exited before the group could record it.
        owned = CodexProcessGroup(gone.pid)
    owned.pid = other_process.pid  # The system gave its ID to another process.
    signals = []
    monkeypatch.setattr(os, "killpg", lambda *args: signals.append(args))
    if ask == "send":
        owned.send(signal.SIGKILL)
    else:
        assert owned._alive() is False
    assert owned.released
    assert signals == []


def test_unreadable_leader_is_not_taken_for_a_reused_id(monkeypatch):
    from subagents.codex_process import CodexProcessGroup

    owned = CodexProcessGroup(os.getpid())
    signals = []
    monkeypatch.setattr(os, "killpg", lambda *args: signals.append(args))

    def denied(self, monotonic=False):
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil._psplatform.Process, "create_time", denied)
    with pytest.raises(psutil.AccessDenied):
        owned.send(signal.SIGKILL)
    assert not owned.released
    assert signals == []


def test_process_that_does_not_lead_its_group_is_refused(monkeypatch):
    from subagents.codex_process import CodexProcessGroup

    follower = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    signals = []
    monkeypatch.setattr(os, "killpg", lambda *args: signals.append(args))
    try:
        owned = CodexProcessGroup(follower.pid)
        with pytest.raises(RuntimeError, match="ownership changed"):
            owned.send(signal.SIGKILL)
        assert not owned.released
        assert signals == []
    finally:
        follower.communicate(b"\n")


@pytest.fixture
def stored():
    """Store a session as the thread's idle app-server."""
    from codex_runtime_fixtures import _reset_runtime
    from subagents import codex_runtime

    _reset_runtime()
    yield lambda session: codex_runtime._APP_SESSIONS.__setitem__("process-family", session)
    _reset_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("set_aside", [False, True])
async def test_shutdown_finishes_when_the_id_of_an_exited_app_server_is_reused(
    tmp_path, monkeypatch, stored, other_process, set_aside,
):
    from subagents import codex_runtime, codex_runtime_support

    session, lock, child = await launch(tmp_path, monkeypatch)
    try:
        stored(session)
        session._request_terminate()  # A Stop that returned without waiting for the exit.
        if set_aside:
            assert codex_runtime_support.set_aside_closing_session("process-family")
            assert len(codex_runtime_support._SET_ASIDE_SESSIONS) == 1
        await asyncio.wait_for(session._proc.wait(), 5)
        session._process_group.pid = other_process.pid
        await codex_runtime.shutdown_all()
        assert codex_runtime._APP_SESSIONS == {}
        assert codex_runtime_support._SET_ASIDE_SESSIONS == {}
        assert other_process.poll() is None
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
@pytest.mark.parametrize("child_runs", [False, True])
async def test_exited_app_server_is_kept_only_while_its_children_run(
    tmp_path, monkeypatch, stored, child_runs,
):
    from subagents import codex_runtime, codex_runtime_support

    session, lock, child = await launch(tmp_path, monkeypatch, parent_exit=True)
    try:
        stored(session)
        session._closing = True
        if not child_runs:
            os.kill(child, signal.SIGKILL)
            async with asyncio.timeout(5):
                while session._process_group._alive():
                    await asyncio.sleep(.01)
            session._process_group.released = False  # Nobody has confirmed the exit yet.
        assert session.returncode == 0
        assert codex_runtime_support.set_aside_closing_session("process-family")
        assert codex_runtime._APP_SESSIONS == {}
        assert len(codex_runtime_support._SET_ASIDE_SESSIONS) == child_runs
        await codex_runtime.shutdown_all()
        assert_writer_released(lock)
    finally:
        await cleanup(session, child)


@pytest.mark.parametrize("refused", ["getsid", "create_time"])
def test_app_server_whose_group_cannot_be_checked_stays_tracked(monkeypatch, stored, other_process, refused):
    from subagents import codex_runtime, codex_runtime_support
    from subagents.codex_process import CodexProcessGroup

    session = SimpleNamespace(closing=True, returncode=0, _process_group=CodexProcessGroup(other_process.pid))
    stored(session)

    def refuse(*_args, **_kwargs):
        raise OSError("refused")

    monkeypatch.setattr(os if refused == "getsid" else psutil._psplatform.Process, refused, refuse)
    assert codex_runtime_support.set_aside_closing_session("process-family")
    assert codex_runtime._APP_SESSIONS == {}
    assert list(codex_runtime_support._SET_ASIDE_SESSIONS.values()) == [("process-family", session)]


@pytest.mark.asyncio
async def test_group_permission_failure_is_not_cleanup_success(monkeypatch):
    from subagents.codex_process import CodexProcessGroup

    owned = CodexProcessGroup(os.getpid())
    monkeypatch.setattr(owned, "_assert_binding", lambda: None)
    def denied(*_args):
        raise PermissionError("signal denied")
    monkeypatch.setattr(os, "killpg", denied)
    with pytest.raises(TimeoutError):
        await owned.wait(.1)
    assert not owned.released


def test_killed_group_is_not_signalled_again(monkeypatch):
    from subagents.codex_process import CodexProcessGroup

    owned = CodexProcessGroup(os.getpid())
    monkeypatch.setattr(owned, "_assert_binding", lambda: None)
    signals = []

    def darwin_killpg(pgid, selected_signal):
        # Darwin denies signals to a group whose members are all unreaped zombies.
        if signals:
            raise PermissionError("group already killed")
        signals.append((pgid, selected_signal))

    monkeypatch.setattr(os, "killpg", darwin_killpg)
    owned.send(signal.SIGKILL)
    owned.send(signal.SIGKILL)
    owned.send(signal.SIGTERM)
    assert signals == [(os.getpid(), signal.SIGKILL)]


@pytest.mark.asyncio
async def test_exact_stop_then_fence_terminate_succeeds(tmp_path, monkeypatch):
    # Hard-cap Stop kills first, then the fence terminates the same session.
    session, lock, child = await launch(tmp_path, monkeypatch)
    try:
        session._request_terminate()
        await session.terminate(timeout=1)
        assert_writer_released(lock)
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
async def test_natural_launcher_exit_still_releases_native_writer(tmp_path, monkeypatch):
    exits = []

    async def on_exit(code, error):
        exits.append((code, error))

    session, lock, child = await launch(
        tmp_path, monkeypatch, parent_exit=True, closed_stdio=True, on_exit=on_exit,
    )
    try:
        await asyncio.wait_for(asyncio.shield(session._reader), 1)
        assert exits == [(0, "")]
        assert_writer_released(lock)
        assert not session._closing
    finally:
        await cleanup(session, child)


@pytest.mark.asyncio
@pytest.mark.parametrize("hangs_after_eof", [False, True])
async def test_launcher_exit_after_stdout_eof_is_bounded(tmp_path, monkeypatch, hangs_after_eof):
    from subagents import codex_app_server_reader

    monkeypatch.setattr(codex_app_server_reader, "PROCESS_EXIT_TIMEOUT_SECONDS", .25, raising=False)
    exits = []

    async def on_exit(code, error):
        exits.append((code, error))

    session = CodexAppServerSession(
        binary=sys.executable, task=None, control_only=True, on_exit=on_exit,
    )
    monkeypatch.setattr(session, "build_env", lambda: dict(os.environ))
    monkeypatch.setattr(session, "build_cmd", lambda: [
        sys.executable, "-c", "import os, sys, time; os.close(1); time.sleep(float(sys.argv[1]))",
        "60" if hangs_after_eof else ".05",
    ])

    async def initialize():
        return None

    monkeypatch.setattr(session, "_initialize", initialize)
    await session.start()
    try:
        await asyncio.wait_for(asyncio.shield(session._reader), 1)
        assert len(exits) == 1
        if hangs_after_eof:
            assert exits[0][0] == -signal.SIGKILL
            assert "TimeoutError" in exits[0][1]
        else:
            assert exits == [(0, "")]
        assert session._process_group.released
        assert not session._closing
    finally:
        await session.terminate(timeout=1)
