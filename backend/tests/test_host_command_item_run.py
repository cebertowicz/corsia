"""A host-access command that uses a saved item, run for real: the value reaches only the command and its
descendants, never its environment or output, and the socket and client are gone once it returns.

The command runs under a real process owner, without its sandbox envelope; the lease is a fixed record.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from automation import script_blanking, script_clients, script_item_given
from host_access import processes, socket_peer
from infra.database import get_db
from infra.host_access_lease_types import LeaseNotFoundError
from tests.test_host_command_items import NAME, OWNER, VALUE, world  # noqa: F401 - world is a fixture
from tests.test_script_item_proxy import socket_parent
from tools import shell_host_run

OTHER = "deploy-token"
_USE = '"$' + "(corsia item " + NAME + ')"'
_S5 = ("This host-access approval doesn't list that saved item. Ask for host access that lists it in "
       "saved_items.")
_S6 = ("That saved item is no longer available to this command: the host access ended, or the item can no "
       "longer be used by this agent.")
_S8 = ("The command didn't run: it uses a saved item, and CORSIA couldn't read the saved values it hides from "
       "the command's output.")

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="needs a unix socket peer")


@pytest.fixture
def run(world, tmp_path, monkeypatch):  # noqa: F811 - the imported fixture
    owner = processes.ProcessOwner(runtime_dir=tmp_path / "rt", term_grace_seconds=0.05, kill_grace_seconds=1.0)
    monkeypatch.setattr(socket_peer, "PROCESS_OWNER", owner)
    # Where this test's shell may bind; the run uses the real roots.
    monkeypatch.setattr(shell_host_run, "corsia_temp_root", socket_parent)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda _thread: socket_parent())
    state = SimpleNamespace(
        owner=owner, out=tmp_path / "out", lease={
            "id": "lease-1", "revision": 3, "state": "active",
            "saved_items": [{"name": NAME, "label": "Billing key"}, {"name": OTHER, "label": "Deploy token"}]},
    )
    state.out.mkdir()

    def lease(lease_id, **_kwargs):
        if state.lease is None:
            raise LeaseNotFoundError("host-access lease not found")
        return state.lease

    monkeypatch.setattr(shell_host_run, "get_lease", lease)
    monkeypatch.setattr(script_item_given, "get_lease", lease)
    monkeypatch.setattr(shell_host_run, "execution_envelope_for_consumed_action", lambda *args, **kwargs: object())

    async def envelope(command, cwd, _envelope):
        return None, ["/bin/bash", "--noprofile", "--norc", "-c", command]

    monkeypatch.setattr(shell_host_run, "prepare_execution_envelope", envelope)

    async def spawn(command: str, *, timeout: int = 30, owner=None):
        return await shell_host_run.spawn_command(
            command, state.out, SimpleNamespace(lease_id="lease-1", lease_revision=3, permit_id="permit-1"),
            owner=owner or state.owner, leased=True, thread_id=OWNER, turn_id="turn-1", grant_policies=[],
            policies=[], agent_account=None, env={"PATH": os.environ.get("PATH", "")}, cwd_fd=None,
            timeout_seconds=timeout, background=False,
            long_call=SimpleNamespace(spawn_options={}, started_message=lambda handle: "started"),
            build_profile=lambda *a, **k: "", build_argv=lambda *a, **k: [],
        )

    state.spawn = spawn
    return state


def _audit_rows() -> list[tuple]:
    db = get_db()
    try:
        return db.execute("SELECT item, site, thread_id, result, script_id FROM saved_login_fill_audit "
                          "ORDER BY id").fetchall()
    finally:
        db.close()


def _gone(paths: list[str]) -> bool:
    return all(path and not Path(path).exists() for path in paths)


@pytest.mark.asyncio
async def test_the_command_gets_the_value_and_nothing_else_does(run, caplog):
    caplog.set_level(logging.DEBUG)
    command = (f"printf %s {_USE} > given; env > environment; "
               'printf %s "$CORSIA_SCRIPT_GIVEN_SOCKET" > socket; printf %s "${PATH%%:*}" > client; '
               f"printf 'out:%s' {_USE}; printf 'err:%s' {_USE} >&2")
    owned, _started = await run.spawn(command)
    assert owned.returncode == 0
    assert (run.out / "given").read_text() == VALUE
    environment = (run.out / "environment").read_text()
    assert VALUE not in environment and "CORSIA_SCRIPT_GIVEN_SOCKET=" in environment
    assert owned.stdout.startswith(b"out:") and VALUE.encode() not in owned.stdout
    assert owned.stderr.startswith(b"err:") and VALUE.encode() not in owned.stderr
    log = owned.record.log_path.read_bytes()
    assert b"out:" in log and VALUE.encode() not in log
    # One history row per value given, under the command's site and no script.
    assert [tuple(row) for row in _audit_rows()] == [(NAME, "command", OWNER, "filled", None)] * 3
    socket_path, client_dir = (run.out / "socket").read_text(), (run.out / "client").read_text()
    assert Path(client_dir).name.startswith("command-client-")
    assert _gone([socket_path, str(Path(socket_path).parent), client_dir])
    assert VALUE not in caplog.text


@pytest.mark.asyncio
async def test_the_values_written_forms_are_hidden_in_both_streams(run):
    from urllib.parse import quote

    from infra import key_store

    odd = 'Odd-value/"quoted"&more+42'  # gitleaks:allow - a test fixture, not a credential
    key_store.add_entry("odd-key", "Odd key", "", added_by_thread_id=None, added_by_name=None)
    key_store.set_value("odd-key", odd)
    run.lease["saved_items"].append({"name": "odd-key", "label": "Odd key"})
    forms = ("import sys,json,urllib.parse; v=sys.stdin.read(); "
             "print(v); print(urllib.parse.quote(v, safe='')); print(json.dumps(v))")
    use = '"$' + '(corsia item odd-key)"'
    owned, _started = await run.spawn(
        f"printf %s {use} | python3 -c \"{forms}\"; printf %s {use} | python3 -c \"{forms}\" >&2")
    assert owned.returncode == 0 and owned.stdout.count(b"\n") == 3
    for stream in (owned.stdout.decode(), owned.stderr.decode(), owned.record.log_path.read_text()):
        for form in (odd, quote(odd, safe=""), json.dumps(odd)):
            assert form not in stream


#: The program at the end of the input form: it reads the value from its input, then reads the argument list of
#: every process it can see in the command (the shell that runs it and all of that shell's descendants). It prints
#: counts and a digest, then the value itself, which CORSIA must blank.
_INPUT_PROBE = """
import hashlib, sys
import psutil

value = sys.stdin.read()
shell = psutil.Process().parent()
argvs = []
for process in [shell, *shell.children(recursive=True)]:
    try:
        argvs.append(process.cmdline())
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        pass
print("digest", hashlib.sha256(value.encode()).hexdigest())
bare = value.removesuffix("\\n")
print("read", len(argvs), "with-value", sum(any(bare in word for word in argv) for argv in argvs),
      "shell-runs-the-command", any("corsia item" in word for word in argvs[0]))
print("value:" + value)
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["'%s'", "'%s\\n'"])
async def test_the_input_form_gives_the_value_on_input_and_in_no_argument_list(run, form):
    # What the probe can't see, it can't see by construction: the substitution's client exits before printf runs,
    # and its argument list is ``corsia item NAME``; printf is bash's builtin in a forked copy of the shell,
    # which keeps the shell's own argument list (the command text) and runs no program.
    probe = run.out / "probe.py"
    probe.write_text(_INPUT_PROBE)
    program = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(probe))}"
    owned, _started = await run.spawn(f"printf {form} {_USE} | {program}")
    assert owned.returncode == 0, owned.stderr
    expected = VALUE + ("\n" if "\\n" in form else "")
    lines = owned.stdout.decode().splitlines()
    assert lines[0] == "digest " + hashlib.sha256(expected.encode()).hexdigest()
    read, with_value, shell_line = lines[1].split()[1], lines[1].split()[3], lines[1].split()[5]
    assert int(read) >= 2 and with_value == "0" and shell_line == "True"
    # The value the program prints back is blanked, as in any other output.
    assert lines[2].startswith("value:") and VALUE.encode() not in owned.stdout
    assert VALUE.encode() not in owned.record.log_path.read_bytes()
    assert [tuple(row) for row in _audit_rows()] == [(NAME, "command", OWNER, "filled", None)]


@pytest.mark.asyncio
async def test_a_command_without_an_item_gets_no_socket(run):
    owned, _started = await run.spawn('printf %s "${CORSIA_SCRIPT_GIVEN_SOCKET-none}"; command -v corsia || true')
    assert owned.stdout == b"none"


@pytest.mark.asyncio
async def test_only_the_names_both_in_the_command_and_the_lease_are_given(run):
    # The lease lists the other item, but the command's own substitution doesn't name it.
    owned, _started = await run.spawn(f": {_USE}; corsia item {OTHER}")
    assert owned.returncode == 1 and owned.stderr.decode().strip() == _S5
    assert [row[0] for row in _audit_rows()] == [NAME]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoked", "revised", "ended", "fill-scope"])
async def test_an_item_no_longer_available_is_refused_mid_run(run, monkeypatch, change):
    if change == "revoked":
        run.lease = {**run.lease, "state": "revoked"}
    elif change == "revised":
        run.lease = {**run.lease, "revision": 4}
    elif change == "ended":
        run.lease = None
    else:
        from automation import script_items
        from infra.key_store_values import KeyStoreError

        def refuse(owner, use, *, db=None):
            raise script_items.ItemsUnavailable from KeyStoreError("gone")

        monkeypatch.setattr(script_item_given, "check_use", refuse)
    owned, _started = await run.spawn(f"v={_USE}")
    assert owned.returncode == 1 and owned.stderr.decode().strip() == _S6
    assert _audit_rows() == []


@pytest.mark.asyncio
async def test_a_process_outside_the_command_is_not_answered(run, caplog):
    caplog.set_level(logging.WARNING)
    command = f'v={_USE}; printf %s "$CORSIA_SCRIPT_GIVEN_SOCKET" > socket; sleep 3; printf %s "$v" > given'
    task = asyncio.create_task(run.spawn(command))
    for _ in range(100):
        if (run.out / "socket").exists() and (run.out / "socket").read_text():
            break
        await asyncio.sleep(0.05)
    reader, writer = await asyncio.open_unix_connection((run.out / "socket").read_text())
    # The socket closes a refused peer without reading its line. On Linux, closing with unread data sends a reset
    # instead of end-of-file, and a reset that lands before the write breaks the pipe; each is the same refusal.
    received = b""
    try:
        writer.write(json.dumps({"name": NAME}).encode() + b"\n")
        await writer.drain()
        received = await asyncio.wait_for(reader.read(), timeout=5)
    except (ConnectionResetError, BrokenPipeError):
        pass
    assert received == b"" and VALUE.encode() not in received
    writer.close()
    owned, _started = await task
    assert owned.returncode == 0 and (run.out / "given").read_text() == VALUE
    assert len(_audit_rows()) == 1
    assert "refused a process outside the run" in caplog.text


@pytest.mark.asyncio
async def test_the_socket_and_client_go_away_on_a_timeout_and_an_exception(run):
    command = 'printf %s "$CORSIA_SCRIPT_GIVEN_SOCKET" > socket; printf %s "${PATH%%:*}" > client; sleep 30; ' + _USE
    assert await run.spawn(command, timeout=1) == "Error: Command timed out after 1 seconds"
    assert _gone([(run.out / "socket").read_text(), (run.out / "client").read_text()])

    seen: dict[str, str] = {}

    async def failing(argv, **kwargs):
        seen.update(socket=kwargs["env"]["CORSIA_SCRIPT_GIVEN_SOCKET"], client=kwargs["env"]["PATH"].split(":")[0])
        assert Path(seen["socket"]).exists() and Path(seen["client"], "corsia").exists()
        raise RuntimeError("spawn failed")

    with pytest.raises(RuntimeError, match="spawn failed"):
        await run.spawn(_USE, owner=SimpleNamespace(spawn=failing))
    assert _gone([seen["socket"], str(Path(seen["socket"]).parent), seen["client"]])


@pytest.mark.asyncio
async def test_unreadable_saved_values_stop_the_command(run, monkeypatch):
    def unreadable():
        raise script_blanking.Unchecked

    monkeypatch.setattr(script_blanking, "saved_values", unreadable)
    owner = SimpleNamespace(spawn=AsyncMock())
    assert await run.spawn(f"printf hi {_USE}", owner=owner) == _S8
    owner.spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_read_logs_its_type_only(run, monkeypatch, caplog):
    def failing(*args, **kwargs):
        raise RuntimeError(f"history write failed for {VALUE}")

    monkeypatch.setattr(script_item_given, "audit", failing)
    caplog.set_level(logging.DEBUG)
    owned, _started = await run.spawn(f"v={_USE}")
    assert owned.returncode == 1 and owned.stderr.decode().strip() == "The saved item couldn't be read."
    assert "RuntimeError" in caplog.text and "lease-1" in caplog.text and VALUE not in caplog.text


def test_a_saved_login_is_never_given_to_a_command(world):  # noqa: F811 - the imported fixture
    from automation.script_items import ItemUse, RunItems

    login = RunItems(owner=OWNER, script_id=None, uses=(ItemUse(None, "login-1", "Bank", None),),
                     lease_id="lease-1", lease_revision=3)
    assert script_item_given._give(login, None) == {"error": _S5}
    assert script_item_given._give(login, "login-1") == {"error": _S5}
    assert _audit_rows() == []
