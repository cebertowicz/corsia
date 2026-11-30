"""A socket that gives a saved value answers only a process in the group it serves.

The kernel's peer pid (macOS LOCAL_PEERPID, Linux SO_PEERCRED) is read at connect time. A process outside the
group, or one whose pid can't be read, is closed before its request is read, with no answer and no history row.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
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


def _record(pgid, **fields):
    return SimpleNamespace(pgid=pgid, permit_id=fields.get("permit_id"), thread_id=fields.get("thread_id"),
                           turn_id=fields.get("turn_id"))


def test_a_command_check_passes_only_its_own_permits_group(monkeypatch):
    monkeypatch.setattr(socket_peer, "peer_group", lambda _sock: 700)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="other"), _record(800, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is False
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is True


def test_a_script_check_passes_only_its_own_runs_group(monkeypatch):
    monkeypatch.setattr(socket_peer, "peer_group", lambda _sock: 700)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(
        _record(700, thread_id="other", turn_id="script:r1"), _record(700, thread_id="t", turn_id="script:r2")))
    assert socket_peer.in_script_run("t", "r1")(object()) is False
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, thread_id="t", turn_id="script:r1")))
    assert socket_peer.in_script_run("t", "r1")(object()) is True


def test_a_peer_with_no_group_never_passes(monkeypatch):
    monkeypatch.setattr(socket_peer, "peer_group", lambda _sock: None)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", _owner(_record(700, permit_id="p")))
    assert socket_peer.in_command("p")(object()) is False


def test_a_peer_that_exited_has_no_group(monkeypatch):
    monkeypatch.setattr(socket_peer, "peer_pid", lambda _sock: 4321)

    def gone(_pid):
        raise ProcessLookupError

    monkeypatch.setattr(socket_peer.os, "getpgid", gone)
    assert socket_peer.peer_group(object()) is None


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


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="needs a kernel peer pid")
async def test_the_real_kernel_serves_a_child_in_the_group_and_refuses_one_outside(world, monkeypatch):  # noqa: F811
    """A ``"$(corsia item …)"`` child of the served group gets the value; this test process, outside it, doesn't."""
    groups: list[int] = []
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", SimpleNamespace(
        running_records=lambda: tuple(_record(group, permit_id="p") for group in groups)))
    client = world.tmp / "bin"
    client.mkdir()
    shutil.copy(BACKEND / "cli_github.py", client / "corsia")
    (client / "corsia").chmod(0o700)
    env = {"PATH": f"{client}:{os.environ.get('PATH', '')}", GIVEN_ENV: str(world.socket)}
    async with given_items(world.socket, world.run, peer=socket_peer.in_command("p")):
        # A command in its own group, as the process owner starts one, waits until its group is listed.
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", 'read _ && printf %s "$(corsia item ' + GIVEN + ')"', env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        groups.append(os.getpgid(process.pid))
        assert await _connect_and_ask(world.socket) == b""
        out, _err = await asyncio.wait_for(process.communicate(b"go\n"), timeout=30)
    assert process.returncode == 0 and out == VALUE.encode()
