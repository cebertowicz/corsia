"""A socket that gives a saved value answers only a descendant of the process it serves.

The kernel's peer pid (macOS LOCAL_PEERPID, Linux SO_PEERCRED) is read at connect time and its parent chain walked.
A process outside the tree, reparented out of it, or whose pid or parents can't be read, is closed before its
request is read, with no answer and no history row.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import shutil
import socket
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from automation.script_item_given import SOCKET_ENV as GIVEN_ENV, given_items
from host_access import socket_peer
from infra.database import get_db
from tests.linux_sandbox_test_support import linux_sandbox_root  # noqa: F401 - the shared fixture
from tests.test_linux_shell_sandbox_real import linux_box  # noqa: F401 - the shared fixture
from tests.test_script_item_given import GIVEN, VALUE, world  # noqa: F401 - the shared fixture

BACKEND = Path(__file__).resolve().parents[1]


class _Sock:
    def __init__(self, answer: bytes | Exception):
        self.answer = answer
        self.asked: tuple | None = None

    def getsockopt(self, level, option, size):
        self.asked = (level, option, size)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_macos_reads_local_peerpid(monkeypatch):
    monkeypatch.setattr(socket_peer.sys, "platform", "darwin")
    sock = _Sock(struct.pack("i", 4321))
    assert socket_peer.peer_pid(sock) == 4321
    assert sock.asked == (0, 2, 4)


def test_linux_reads_so_peercred(monkeypatch):
    monkeypatch.setattr(socket_peer.sys, "platform", "linux")
    if not hasattr(socket, "SO_PEERCRED"):
        monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)
    sock = _Sock(struct.pack("3i", 4321, 501, 20))
    assert socket_peer.peer_pid(sock) == 4321
    assert sock.asked == (socket.SOL_SOCKET, socket.SO_PEERCRED, 12)


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("answer", [OSError("not a socket"), b"", struct.pack("i", 0)])
def test_an_unreadable_peer_has_no_pid(monkeypatch, platform, answer):
    monkeypatch.setattr(socket_peer.sys, "platform", platform)
    if not hasattr(socket, "SO_PEERCRED"):
        monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)
    if platform == "linux" and answer == struct.pack("i", 0):
        answer = struct.pack("3i", 0, 0, 0)
    assert socket_peer.peer_pid(_Sock(answer)) is None


def test_an_unknown_platform_has_no_pid(monkeypatch):
    monkeypatch.setattr(socket_peer.sys, "platform", "win32")
    assert socket_peer.peer_pid(_Sock(struct.pack("i", 4321))) is None


def _owner(*records):
    return SimpleNamespace(running_records=lambda: records)


def _record(pid, **fields):
    return SimpleNamespace(pid=pid, permit_id=fields.get("permit_id"), thread_id=fields.get("thread_id"),
                           turn_id=fields.get("turn_id"))


class _Proc:
    """A fake psutil process whose parent chain is given; ``fail`` raises at that pid."""

    def __init__(self, pid, chain, fail=None):
        self.pid, self._chain, self._fail = pid, chain, fail

    def parent(self):
        if self.pid == self._fail:
            raise socket_peer.psutil.AccessDenied(self.pid)
        parent = self._chain.get(self.pid)
        return None if parent is None else _Proc(parent, self._chain, self._fail)


def _tree(monkeypatch, chain, fail=None):
    def process(pid):
        if pid not in chain and pid not in chain.values():
            raise socket_peer.psutil.NoSuchProcess(pid)
        return _Proc(pid, chain, fail)

    monkeypatch.setattr(socket_peer.psutil, "Process", process)


def test_a_command_check_passes_only_a_descendant_of_its_own_permits_process(monkeypatch):
    _tree(monkeypatch, {900: 800, 800: 700, 700: 1})
    monkeypatch.setattr(socket_peer, "peer_pid", lambda _sock: 900)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="other"), _record(600, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is False
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is True


def test_a_script_check_passes_only_a_descendant_of_its_own_run(monkeypatch):
    _tree(monkeypatch, {900: 700, 700: 1})
    monkeypatch.setattr(socket_peer, "peer_pid", lambda _sock: 900)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(
        _record(700, thread_id="other", turn_id="script:r1"), _record(700, thread_id="t", turn_id="script:r2")))
    assert socket_peer.in_script_run("t", "r1")(object()) is False
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, thread_id="t", turn_id="script:r1")))
    assert socket_peer.in_script_run("t", "r1")(object()) is True


def test_a_peer_with_no_pid_never_passes(monkeypatch):
    monkeypatch.setattr(socket_peer, "peer_pid", lambda _sock: None)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is False


def test_a_peer_that_exited_is_refused(monkeypatch):
    _tree(monkeypatch, {800: 700})
    assert socket_peer.descends_from(4321, {700}) is False


def test_a_parent_that_cant_be_read_refuses(monkeypatch):
    _tree(monkeypatch, {900: 800, 800: 700}, fail=800)
    assert socket_peer.descends_from(900, {700}) is False
    assert socket_peer.descends_from(800, {800}) is True


def test_a_chain_deeper_than_the_limit_refuses(monkeypatch):
    depth = socket_peer._MAX_DEPTH
    chain = {pid: pid - 1 for pid in range(2, depth + 3)}
    _tree(monkeypatch, chain)
    assert socket_peer.descends_from(depth, {1}) is True
    assert socket_peer.descends_from(depth + 1, {1}) is False


def test_no_served_process_refuses_without_reading(monkeypatch):
    monkeypatch.setattr(socket_peer.psutil, "Process", lambda _pid: pytest.fail("nothing to serve"))
    assert socket_peer.descends_from(900, set()) is False


def _rows() -> int:
    db = get_db()
    try:
        return db.execute("SELECT COUNT(*) FROM saved_login_fill_audit").fetchone()[0]
    finally:
        db.close()


async def _connect_and_ask(path: Path) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(path))
    try:
        writer.write(json.dumps({"name": GIVEN}).encode() + b"\n")
        await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    try:
        return await asyncio.wait_for(reader.read(), timeout=5)
    except ConnectionResetError:
        return b""
    finally:
        writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["refuses", "raises"])
async def test_a_refused_peer_gets_no_answer_no_row_and_a_fixed_log(world, caplog, check):  # noqa: F811
    def peer(_sock):
        if check == "raises":
            raise RuntimeError(VALUE)
        return False

    before = _rows()
    with caplog.at_level(logging.WARNING, logger="automation.script_item_given"):
        async with given_items(world.socket, world.run, peer=peer):
            assert await _connect_and_ask(world.socket) == b""
    assert _rows() == before
    assert "refused a process outside the run" in caplog.text
    assert VALUE not in caplog.text and "RuntimeError" not in caplog.text


def _client(folder: Path) -> Path:
    folder.mkdir()
    shutil.copy(BACKEND / "cli_github.py", folder / "corsia")
    (folder / "corsia").chmod(0o700)
    return folder


def _served(pids: list[int]) -> SimpleNamespace:
    return SimpleNamespace(running_records=lambda: tuple(_record(pid, permit_id="p") for pid in pids))


#: Starts its arguments in a new session and process group, as bubblewrap's --new-session does.
_SETSID = "import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])"
#: Leaves its parent, sends its output to $OUT (so it holds none of the test's pipes), waits up to ten seconds
#: until it is reparented, then runs its arguments.
_ORPHAN = ("import os, sys, time\n"
           "parent = os.getpid()\n"
           "if os.fork(): os._exit(0)\n"
           "out = os.open(os.environ['OUT'], os.O_WRONLY | os.O_CREAT, 0o600)\n"
           "os.dup2(out, 0); os.dup2(out, 1); os.dup2(out, 2)\n"
           "deadline = time.monotonic() + 10\n"
           "while os.getppid() == parent and time.monotonic() < deadline: time.sleep(0.01)\n"
           "os.execvp(sys.argv[1], sys.argv[1:])")


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="needs a kernel peer pid")
async def test_the_real_kernel_serves_a_grandchild_in_a_new_session_and_refuses_one_outside(world, monkeypatch):  # noqa: F811
    """A ``"$(corsia item …)"`` grandchild that called ``setsid()`` gets the value; this test process doesn't."""
    served: list[int] = []
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _served(served))
    client = _client(world.tmp / "bin")
    env = {"PATH": f"{client}:{os.environ.get('PATH', '')}", GIVEN_ENV: str(world.socket)}
    command = f'read _ && printf %s "$({shlex.quote(sys.executable)} -c {shlex.quote(_SETSID)} corsia item {GIVEN})"'
    async with given_items(world.socket, world.run, peer=socket_peer.in_command("p")):
        # A command in its own group, as the process owner starts one, waits until its pid is listed.
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", command, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        served.append(process.pid)
        assert await _connect_and_ask(world.socket) == b""
        out, err = await asyncio.wait_for(process.communicate(b"go\n"), timeout=30)
    assert process.returncode == 0 and out == VALUE.encode(), err


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="needs a kernel peer pid")
async def test_the_real_kernel_refuses_an_orphan_reparented_out_of_the_served_process(world, monkeypatch):  # noqa: F811
    """A child the served command left behind, once reparented, no longer descends from it and gets nothing."""
    served: list[int] = []
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _served(served))
    client = _client(world.tmp / "bin")
    out_file = world.tmp / "orphan.out"
    env = {"PATH": f"{client}:{os.environ.get('PATH', '')}", GIVEN_ENV: str(world.socket), "OUT": str(out_file)}
    command = (f'read _ && {shlex.quote(sys.executable)} -c {shlex.quote(_ORPHAN)} '
               f'/bin/sh -c "corsia item {GIVEN}; echo exit=\\$?" && read _')
    async with given_items(world.socket, world.run, peer=socket_peer.in_command("p")):
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", command, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        served.append(process.pid)
        assert process.stdin is not None
        process.stdin.write(b"go\n")
        await process.stdin.drain()
        for _ in range(300):
            if "exit=" in (out_file.read_text() if out_file.exists() else ""):
                break
            await asyncio.sleep(0.1)
        # The served command is still running while the orphan asks.
        assert process.returncode is None
        await asyncio.wait_for(process.communicate(b"done\n"), timeout=30)
    text = out_file.read_text()
    assert "exit=" in text and "exit=0" not in text and VALUE not in text, text


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("bwrap"), reason="Linux with bubblewrap required")
async def test_a_client_inside_the_bubblewrap_envelope_is_served(linux_box, world, monkeypatch):  # noqa: F811
    """bubblewrap's --new-session puts the client in a new group; it still descends from the spawned envelope."""
    box = linux_box
    served: list[int] = []
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _served(served))
    folder = box.workspace / "s"
    folder.mkdir()
    sock = folder / "v"
    client = _client(box.workspace / "bin")
    command = (f'export PATH={shlex.quote(str(client))}:"$PATH" {GIVEN_ENV}={shlex.quote(str(sock))}; '
               f'read _ && printf %s "$(corsia item {GIVEN})"')
    async with given_items(sock, world.run, peer=socket_peer.in_command("p")):
        process = await asyncio.create_subprocess_exec(
            *box.argv_for(command),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        served.append(process.pid)
        out, err = await asyncio.wait_for(process.communicate(b"go\n"), timeout=30)
    assert process.returncode == 0 and out == VALUE.encode(), err
