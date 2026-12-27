"""Removing CORSIA's own model server stops it first; a server the person runs is left alone."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auth_fixtures import seed_account
from fastapi import FastAPI
from fastapi.testclient import TestClient

TOKEN = "test-token-remove"
STOP_FAILED = "Couldn’t stop the model server. Try again."
PORT = 5217


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from llm.providers import omlx_supervisor as sup

    monkeypatch.setattr(sup, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(sup, "_life", {})
    return sup


@pytest.fixture
def client(runtime):
    seed_account("u-remove", TOKEN)
    from api.network_servers import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def process():
    child = subprocess.Popen(
        ["sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    yield child
    if child.poll() is None:
        child.kill()
    child.wait(timeout=5)


def _own_server(tmp_path) -> str:
    from llm.local_setup_runtime import register_managed_server

    server_id, _key = asyncio.run(register_managed_server(
        port=PORT, base_path=str(tmp_path / "base"), model_dir=str(tmp_path / "models"),
    ))
    return server_id


def _status(server_id: str) -> str:
    from llm import network_discovery as nd

    row = nd.get_server(server_id)
    assert row is not None
    return row["status"]


def _remove(client, server_id: str):
    return client.delete(f"/api/settings/network-servers/{server_id}?token={TOKEN}")


def test_removing_corsias_own_server_stops_its_process(client, runtime, process, tmp_path):
    server_id = _own_server(tmp_path)
    runtime._write_pid(server_id, process.pid)

    response = _remove(client, server_id)

    assert response.status_code == 200, response.text
    assert runtime._process_exited(process.pid)
    assert _status(server_id) == "removed"


def test_a_server_that_will_not_stop_is_not_removed(client, runtime, process, tmp_path, monkeypatch):
    from infra.key_store_servers import resolve_server

    server_id = _own_server(tmp_path)
    runtime._write_pid(server_id, process.pid)
    with monkeypatch.context() as unstoppable:  # undone before the fixture ends the process for real
        unstoppable.setattr(runtime, "SIGTERM_GRACE_S", 0)
        unstoppable.setattr(runtime, "SIGKILL_WAIT_S", 0)
        unstoppable.setattr(runtime.os, "kill", lambda _pid, _sig: None)
        response = _remove(client, server_id)

    assert response.status_code == 500
    assert response.json()["detail"] == STOP_FAILED
    assert _status(server_id) != "removed"
    assert resolve_server(server_id) is not None


def test_a_stop_that_cannot_find_its_process_is_not_a_confirmed_stop(client, runtime, process, tmp_path, monkeypatch):
    """An old record holds only a pid; with the port's owner unreadable nothing proves which process it names."""
    server_id = _own_server(tmp_path)
    runtime._pid_path(server_id).write_text(json.dumps(process.pid))
    monkeypatch.setattr(runtime, "_port_owner_pid", lambda *_a: runtime.process.PORT_OWNER_UNKNOWN)

    response = _remove(client, server_id)

    assert response.status_code == 500
    assert response.json()["detail"] == STOP_FAILED
    assert _status(server_id) != "removed"
    assert process.poll() is None


def test_a_server_that_is_already_stopped_can_be_removed(client, runtime, tmp_path):
    server_id = _own_server(tmp_path)

    response = _remove(client, server_id)

    assert response.status_code == 200, response.text
    assert _status(server_id) == "removed"


def test_a_removed_server_cannot_be_started(client, runtime, tmp_path, monkeypatch):
    server_id = _own_server(tmp_path)
    assert _remove(client, server_id).status_code == 200
    monkeypatch.setattr(runtime, "_spawn_process", lambda *_a: pytest.fail("a removed server must not be launched"))

    response = client.post(f"/api/settings/network-servers/{server_id}/lifecycle/start?token={TOKEN}")

    assert response.status_code == 404


def test_a_start_still_getting_ready_when_the_server_is_removed_launches_nothing(runtime, tmp_path, monkeypatch):
    from llm import network_discovery as nd

    server_id = _own_server(tmp_path)

    def removed_meanwhile(*_a, **_k):
        nd.remove_server(server_id)
        return ["omlx"]

    monkeypatch.setattr(runtime, "_port_owner_pid", lambda *_a: None)
    monkeypatch.setattr(runtime.process, "managed_omlx_argv", removed_meanwhile)
    monkeypatch.setattr(runtime, "_spawn_process", lambda *_a: pytest.fail("a removed server must not be launched"))

    started = asyncio.run(runtime.start_server({"server_id": server_id}))

    assert started["ok"] is False
    assert not runtime._pid_path(server_id).exists()


def test_a_start_that_launched_just_before_the_server_went_is_stopped(client, runtime, process, tmp_path, monkeypatch):
    from llm import network_discovery as nd

    server_id = _own_server(tmp_path)
    remove = nd.remove_server

    def launched_first(sid):
        runtime._write_pid(sid, process.pid)
        return remove(sid)

    monkeypatch.setattr(nd, "remove_server", launched_first)

    response = _remove(client, server_id)

    assert response.status_code == 200, response.text
    assert runtime._process_exited(process.pid)
    assert not runtime._pid_path(server_id).exists()


def test_a_start_beside_the_removal_that_will_not_stop_is_reported_and_removing_again_stops_it(
    client, runtime, process, tmp_path, monkeypatch,
):
    from llm import network_discovery as nd

    server_id = _own_server(tmp_path)
    remove = nd.remove_server

    def launched_first(sid):
        runtime._write_pid(sid, process.pid)
        return remove(sid)

    with monkeypatch.context() as unstoppable:
        unstoppable.setattr(nd, "remove_server", launched_first)
        unstoppable.setattr(runtime, "SIGTERM_GRACE_S", 0)
        unstoppable.setattr(runtime, "SIGKILL_WAIT_S", 0)
        unstoppable.setattr(runtime.os, "kill", lambda _pid, _sig: None)
        response = _remove(client, server_id)

    assert response.status_code == 500
    assert response.json()["detail"] == STOP_FAILED
    assert process.poll() is None

    again = _remove(client, server_id)

    assert again.status_code == 200, again.text
    assert runtime._process_exited(process.pid)
    assert _status(server_id) == "removed"


def _start_corsia() -> None:
    from llm.providers import omlx_startup

    async def start() -> None:
        task = await omlx_startup.adopt_and_upgrade(logging.getLogger("test"))
        if task is not None:
            await task

    asyncio.run(start())


def test_starting_corsia_stops_a_server_removed_while_it_ran(runtime, process, tmp_path):
    """Removing used to leave the process running, and an update restarts CORSIA but not oMLX."""
    from llm import network_discovery as nd

    server_id = _own_server(tmp_path)
    runtime._write_pid(server_id, process.pid)
    nd.remove_server(server_id)

    _start_corsia()

    assert runtime._process_exited(process.pid)
    assert not runtime._pid_path(server_id).exists()
    assert _status(server_id) == "removed"


def test_starting_corsia_leaves_a_persons_removed_server_running(runtime, process):
    from llm import network_discovery as nd

    server_id = nd.upsert_server(
        provider="omlx", instance_id="theirs", instance_name="Theirs", host="127.0.0.1", port=PORT + 1,
        status="online", kind="managed", source="manual",
    )
    runtime._write_pid(server_id, process.pid)
    nd.remove_server(server_id)

    _start_corsia()

    assert process.poll() is None


def test_a_start_during_the_stop_keeps_its_record_and_the_server(client, runtime, process, tmp_path, monkeypatch):
    server_id = _own_server(tmp_path)
    runtime._write_pid(server_id, process.pid)

    async def exited_and_replaced(pid, _seconds):
        process.wait(timeout=5)
        runtime._write_pid(server_id, os.getpid())
        return True

    monkeypatch.setattr(runtime, "_await_exit", exited_and_replaced)

    response = _remove(client, server_id)

    assert response.status_code == 500
    assert response.json()["detail"] == STOP_FAILED
    assert _status(server_id) != "removed"
    assert runtime._read_pid(server_id) == os.getpid()


def test_a_persons_server_is_removed_and_never_stopped(client, runtime, process):
    from llm import network_discovery as nd

    server_id = nd.upsert_server(
        provider="omlx", instance_id="theirs", instance_name="Theirs", host="127.0.0.1", port=PORT + 1,
        status="online", kind="managed", source="manual",
    )
    runtime._write_pid(server_id, process.pid)

    response = _remove(client, server_id)

    assert response.status_code == 200, response.text
    assert _status(server_id) == "removed"
    assert process.poll() is None


def test_an_unknown_server_is_not_found(client):
    assert _remove(client, "ns-nobody").status_code == 404


def test_setting_up_again_starts_a_new_process_with_the_new_key(client, runtime, process, tmp_path, monkeypatch):
    from infra.key_store_servers import resolve_server

    server_id = _own_server(tmp_path)
    old_key = resolve_server(server_id)
    runtime._write_pid(server_id, process.pid)
    assert _remove(client, server_id).status_code == 200

    launched: list[dict] = []

    async def ready(*_a, **_k):
        return None

    def argv(_host, _port, settings, *, managed):
        launched.append(settings)
        return ["omlx"]

    monkeypatch.setattr(runtime, "_port_owner_pid", lambda *_a: process.pid if process.poll() is None else None)
    monkeypatch.setattr(runtime, "_confirm_ready", ready)
    monkeypatch.setattr(runtime.process, "managed_omlx_argv", argv)
    monkeypatch.setattr(runtime, "_spawn_process", lambda _argv, _log, _key: subprocess.CompletedProcess(_argv, 0))
    monkeypatch.setattr(subprocess.CompletedProcess, "pid", os.getpid(), raising=False)

    assert _own_server(tmp_path) == server_id
    started = asyncio.run(runtime.start_server({"server_id": server_id}))

    assert started["ok"] is True and not started.get("already_running"), started
    new_key = resolve_server(server_id)
    assert new_key and new_key != old_key
    assert launched[0]["api_key"] == new_key
