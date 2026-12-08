"""The socket that gives a script the items its approval gives it: only those, only while they pass the owner's
check, one history row each, and never through an environment variable. Also the run's wiring of both item
sockets, and that an agent's own shell never inherits their names.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from auth_fixtures import OWNER_USER as PERSON
from automation import script_clients, script_items, script_sandbox
from automation.script_item_given import SOCKET_ENV as GIVEN_ENV, given_items
from automation.script_item_proxy import SOCKET_ENV as SEND_ENV
from connections.github_agent import AgentAccountView
from infra import key_store
from infra.database import get_db
from tests.test_script_item_proxy import socket_folder, socket_parent

OWNER = "given-owner"
GIVEN = "signing-key"
SENT = "billing-key"
VALUE = "Fake-signing-value-0123456789"  # gitleaks:allow - a test fixture, not a credential
BACKEND = Path(__file__).resolve().parents[1]
#: These tests are about what the socket gives; which process may connect is test_socket_peer.py's.
ANY_PEER = lambda _sock: True  # noqa: E731


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
               (OWNER, PERSON, "Bookkeeper", None, "t", "t"))
    db.commit()
    db.close()
    for name, label in ((GIVEN, "Signing key"), (SENT, "Billing key")):
        key_store.add_entry(name, label, "", added_by_thread_id=None, added_by_name=None)
        key_store.set_value(name, VALUE if name == GIVEN else "Fake-billing-value-0123456789")  # gitleaks:allow
    entries = script_items.declared(OWNER, [{"name": GIVEN, "given": True}, {"name": SENT, "place": "a.example.com"}],
                                    authenticated=True)
    folder = socket_folder()
    yield SimpleNamespace(run=script_items.for_run(OWNER, "script-1", {"saved_items": entries}, None),
                          socket=folder / "v", folder=folder, tmp=tmp_path)
    shutil.rmtree(folder, ignore_errors=True)


async def _ask(w, name) -> dict:
    async with given_items(w.socket, w.run, peer=ANY_PEER):
        reader, writer = await asyncio.open_unix_connection(str(w.socket))
        writer.write(json.dumps({"name": name}).encode() + b"\n")
        await writer.drain()
        size = int.from_bytes(await reader.readexactly(8), "big")
        answer = json.loads(await reader.readexactly(size))
        writer.close()
    return answer


def _audit() -> list[tuple]:
    db = get_db()
    try:
        return [tuple(row) for row in db.execute(
            "SELECT login_id, item, site, thread_id, result, script_id FROM saved_login_fill_audit ORDER BY id")]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_only_a_given_item_is_answered_with_one_history_row(world):
    assert await _ask(world, GIVEN) == {"value": VALUE}
    assert _audit() == [("", GIVEN, "script", OWNER, "filled", "script-1")]
    for name in (SENT, "not-listed", None, 7):
        answer = await _ask(world, name)
        assert set(answer) == {"error"} and "doesn't give that saved item" in answer["error"]
    assert len(_audit()) == 1


@pytest.mark.asyncio
async def test_a_cleared_item_is_no_longer_given(world):
    key_store.clear_value(GIVEN)
    assert await _ask(world, GIVEN) == {"error": "Saved item is no longer available to this script."}
    assert _audit() == []


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['missing', 'locked', 'unauthorized', 'changed', 'command'])
async def test_unavailable_value_respects_authorization(world, monkeypatch, case):
    from dataclasses import replace
    from automation import script_item_given
    from infra import credential_generations, key_store_values, saved_items

    if case == 'command':
        world.run = replace(world.run, lease_id='lease', lease_revision=1)
        monkeypatch.setattr(script_item_given, '_lease_live', lambda run: True)
    if case == 'locked':
        def locked(*args, **kwargs):
            raise key_store_values.KeyStoreError('locked')
        monkeypatch.setattr(saved_items, 'item_value_for_fill', locked)
    else:
        key_store_values._write({})
    if case == 'missing':
        original = saved_items.item_value_for_fill
        def checked_read(*args, **kwargs):
            assert not get_db().in_transaction
            return original(*args, **kwargs)
        monkeypatch.setattr(saved_items, 'item_value_for_fill', checked_read)
    if case == 'unauthorized':
        from infra import credential_scope
        from infra.database import write_transaction
        with write_transaction(None, scope='test_scope_refusal') as db:
            credential_scope.set_selection(db, 'item', GIVEN,
                {'everyone': False, 'projects': [], 'outside': False, 'agents': []}, expected_revision=0)
        def must_not_read(*args, **kwargs):
            pytest.fail('unauthorized value was read')
        monkeypatch.setattr(saved_items, 'item_value_for_fill', must_not_read)
    if case == 'changed':
        snapshots = iter([1, 2])
        monkeypatch.setattr(credential_generations, 'read_snapshot', lambda *args: next(snapshots))
    expected = (saved_items.MISSING_VALUE_LINE.format(label='Signing key') if case in {'missing', 'command'} else
                'Saved item is no longer available to this script.')
    assert await _ask(world, GIVEN) == {'error': expected}
    assert _audit() == []


async def _ask_raw(w, request: bytes) -> dict:
    async with given_items(w.socket, w.run, peer=ANY_PEER):
        reader, writer = await asyncio.open_unix_connection(str(w.socket))
        writer.write(request)
        await writer.drain()
        size = int.from_bytes(await reader.readexactly(8), "big")
        answer = json.loads(await reader.readexactly(size))
        writer.close()
    return answer


@pytest.mark.asyncio
async def test_the_value_never_reaches_the_log(world, monkeypatch, caplog):
    from automation import script_item_given

    caplog.set_level(logging.DEBUG)
    assert await _ask(world, GIVEN) == {"value": VALUE}
    # Malformed: the request itself carries the value and isn't JSON.
    assert await _ask_raw(world, b'{"name": "' + VALUE.encode() + b'"\n') == {"error": "The saved item couldn't be read."}

    def failing_audit(*args, **kwargs):
        raise RuntimeError(f"history write failed for {VALUE}")

    monkeypatch.setattr(script_item_given, "audit", failing_audit)
    assert await _ask(world, GIVEN) == {"error": "The saved item couldn't be read."}
    key_store.clear_value(GIVEN)
    assert await _ask(world, GIVEN) == {"error": "Saved item is no longer available to this script."}
    logged = "\n".join(record.getMessage() + str(record.exc_info or "") + str(record.exc_text or "")
                       for record in caplog.records)
    assert "RuntimeError" in logged and "JSONDecodeError" in logged
    assert VALUE not in logged and VALUE not in caplog.text


@pytest.mark.asyncio
async def test_the_socket_is_the_owners_only_and_goes_away_with_the_run(world):
    async with given_items(world.socket, world.run, peer=ANY_PEER):
        assert world.socket.stat().st_mode & 0o777 == 0o600
    assert not world.socket.exists()


@pytest.mark.asyncio
async def test_corsia_item_prints_the_value_exactly(world):
    async def item(*args: str, socket: Path | None = world.socket, script: bool = True) -> tuple[int, bytes, bytes]:
        env = {"PATH": os.environ.get("PATH", ""), **({GIVEN_ENV: str(socket)} if socket else {}),
               # A script run always has its tool channel; a host command has none.
               **({"CORSIA_SCRIPT_TOOL_SOCKET": str(world.socket.parent / "t")} if script else {})}
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(BACKEND / "cli_github.py"), "item", *args, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await process.communicate()
        assert process.returncode is not None
        return process.returncode, out, err

    async with given_items(world.socket, world.run, peer=ANY_PEER):
        assert await item(GIVEN) == (0, VALUE.encode(), b"")
        code, out, err = await item(SENT)
        assert code == 1 and out == b"" and b"doesn't give that saved item" in err
        code, _, err = await item()
        assert code == 2 and b"Usage: corsia item" in err
    code, _, err = await item(GIVEN, socket=None)
    assert code == 1 and b"no saved item given to it" in err
    code, out, err = await item(GIVEN, socket=None, script=False)
    assert (code, out, err) == (
        1, b"", b"corsia item works only inside an approved host-access command that lists the item.\n")


def _fake_clients(monkeypatch, tmp_path):
    @asynccontextmanager
    async def fake_channel(*args, **kwargs):
        yield

    monkeypatch.setattr(script_clients, "tool_channel", fake_channel)
    monkeypatch.setattr(script_clients, "github_proxy", fake_channel)
    monkeypatch.setattr(script_clients, "corsia_temp_root", socket_parent)
    monkeypatch.setattr(script_sandbox, "corsia_temp_root_for_bind", lambda thread_id: tmp_path)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda thread_id: tmp_path)


@pytest.mark.asyncio
async def test_a_run_gets_both_item_sockets_by_path_and_never_a_value(world, monkeypatch):
    _fake_clients(monkeypatch, world.tmp)
    view = AgentAccountView("ready", home=str(world.tmp / "agent-home"), login="example")
    async with script_clients._authenticated_client(OWNER, view, world.run, run_id="run-1") as (sockets, _, _, _, item_env):
        assert set(item_env) == {SEND_ENV, GIVEN_ENV}
        assert item_env[SEND_ENV] == str(sockets / "s") and item_env[GIVEN_ENV] == str(sockets / "v")
        assert (sockets / "s").exists() and (sockets / "v").exists()
        assert VALUE not in json.dumps(item_env)
    assert not (sockets / "s").exists() and not (sockets / "v").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["withheld", "none"])
async def test_a_withheld_run_or_one_with_no_items_gets_no_item_socket(world, monkeypatch, case):
    _fake_clients(monkeypatch, world.tmp)
    run = script_items.RunItems(OWNER, "script-1", world.run.uses, withheld=True) if case == "withheld" else None
    view = AgentAccountView("ready", home=str(world.tmp / "agent-home"), login="example")
    async with script_clients._authenticated_client(OWNER, view, run) as (sockets, _, _, _, item_env):
        assert item_env == {}
        assert not (sockets / "s").exists() and not (sockets / "v").exists()


def test_an_agents_own_shell_never_inherits_the_item_socket_names(monkeypatch):
    from tools.shell_environment import safehouse_subprocess_env

    monkeypatch.setenv(SEND_ENV, "/somewhere/s")
    monkeypatch.setenv(GIVEN_ENV, "/somewhere/v")
    env = safehouse_subprocess_env("some-thread")
    assert SEND_ENV not in env and GIVEN_ENV not in env
