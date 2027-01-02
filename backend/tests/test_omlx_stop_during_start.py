"""A Stop or Remove pressed while CORSIA's own model server is still starting is kept."""
from __future__ import annotations

import asyncio
import os
import signal
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI
from held_shell import END_WITH_TEST

ROUTE = "/api/settings/network-servers"
PORT = 5218
# Takes a moment to end when asked, and ends the way a crash does.
SLOW_TO_STOP = ["/bin/sh", "-c", f"trap 'sleep 0.4; exit 1' TERM; while :; do {END_WITH_TEST}; sleep 0.05; done"]


class Starting:
    """A start of CORSIA's own server that waits at one step until the test lets it go on."""

    def __init__(self, sup, monkeypatch, held_at: str) -> None:
        self.sup = sup
        self.held_at = held_at
        self.reached = asyncio.Event()
        self.go_on = asyncio.Event()
        self.pids: list[int] = []
        self.key_calls = 0
        spawn = sup._spawn_process

        def counted(*args):
            child = spawn(*args)
            self.pids.append(child.pid)
            return child

        async def healthy(*_a, **_k):
            await self._hold("health check")
            return "healthy"

        async def key_call(_sid):
            self.key_calls += 1
            await self._hold("key call")

        monkeypatch.setattr(sup, "_spawn_process", counted)
        monkeypatch.setattr(sup, "_wait_for_healthy", healthy)
        monkeypatch.setattr(sup, "require_key", key_call)
        monkeypatch.setattr(sup, "_port_owner_pid", lambda *_a: None)
        monkeypatch.setattr(sup.process, "managed_omlx_argv", lambda *_a, **_k: SLOW_TO_STOP)

    async def _hold(self, step: str) -> None:
        if step == self.held_at and not self.go_on.is_set():
            self.reached.set()
            await self.go_on.wait()

    def running(self) -> list[int]:
        return [pid for pid in self.pids if not self.sup._process_exited(pid)]

    def end(self) -> None:
        self.sup.stop_watching()
        for pid in self.running():
            os.kill(pid, signal.SIGKILL)


@pytest.fixture
def sup(tmp_path, monkeypatch):
    from llm.providers import omlx_supervisor

    monkeypatch.setattr(omlx_supervisor, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(omlx_supervisor, "_life", {})
    return omlx_supervisor


async def _own_server(tmp_path) -> str:
    from llm.local_setup_runtime import register_managed_server

    server_id, _key = await register_managed_server(
        port=PORT, base_path=str(tmp_path / "base"), model_dir=str(tmp_path / "models"),
    )
    return server_id


def _client() -> httpx.AsyncClient:
    from api.network_servers import router
    from infra.auth import require_user

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: {"id": "u-stop"}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("goes_on", ["as it is pressed", "while it is stopping", "once it has stopped"])
@pytest.mark.parametrize("held_at", ["health check", "key call"])
@pytest.mark.parametrize("press", ["stop", "remove"])
async def test_the_server_stays_stopped(sup, tmp_path, monkeypatch, press, held_at, goes_on):
    from infra import settings
    from llm import network_discovery as nd

    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, held_at)
    try:
        async with _client() as client:
            start = asyncio.create_task(client.post(f"{ROUTE}/{server_id}/lifecycle/start"))
            await asyncio.wait_for(starting.reached.wait(), 5)
            pressed = asyncio.create_task(
                client.post(f"{ROUTE}/{server_id}/lifecycle/stop") if press == "stop"
                else client.delete(f"{ROUTE}/{server_id}")
            )
            if goes_on == "as it is pressed":
                await _until(lambda: sup._life.get(server_id) and sup._life[server_id].stopping)
            elif goes_on == "while it is stopping":
                await _until(lambda: sup.process.asked_to_end(starting.pids[0]))
            else:
                await pressed
            starting.go_on.set()
            stopped, started = await pressed, await start
            await asyncio.sleep(0.5)  # an exit read as a crash starts the server again at once

        assert stopped.status_code == 200, stopped.text
        assert len(starting.pids) == 1 and starting.running() == []
        assert not sup._pid_path(server_id).exists()
        if goes_on != "as it is pressed":  # there the start can finish first; the stop still has the last word
            assert started.json()["ok"] is False
        row = nd.get_server(server_id)
        assert row is not None and row["status"] == ("offline" if press == "stop" else "removed")
        if press == "stop":
            assert (settings.get_setting("providers") or {})["omlx"]["autoStart"] is False
    finally:
        starting.end()


async def test_a_crash_during_the_key_call_is_still_recovered(sup, tmp_path, monkeypatch):
    async def nothing_to_reload(*_a, **_k):
        return None

    async def none_loaded(*_a, **_k):
        return []

    monkeypatch.setattr("llm.local_keep_loaded.reload_after_restart", nothing_to_reload)
    monkeypatch.setattr("llm.providers.omlx_lifecycle.read_loaded", none_loaded)
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, "key call")
    try:
        start = asyncio.create_task(sup.start_server({"server_id": server_id}))
        await asyncio.wait_for(starting.reached.wait(), 5)
        os.kill(starting.pids[0], signal.SIGKILL)
        await _until(lambda: sup._process_exited(starting.pids[0]))
        starting.go_on.set()
        await start
        await _until(lambda: len(starting.pids) == 2 and not sup.is_restarting(server_id))

        assert starting.running() == [starting.pids[1]]
        assert sup._read_pid(server_id) == starting.pids[1]
        assert sup._life[server_id].unwatch is not None
    finally:
        starting.end()


async def test_a_stop_while_a_crashed_server_is_being_started_again_is_kept(sup, tmp_path, monkeypatch):
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, "key call")
    starting.go_on.set()
    try:
        assert (await sup.start_server({"server_id": server_id}))["ok"] is True
        starting.go_on.clear()
        os.kill(starting.pids[0], signal.SIGKILL)
        await asyncio.wait_for(starting.reached.wait(), 5)

        assert (await sup.stop_server({"server_id": server_id}))["ok"] is True
        await asyncio.sleep(0.5)

        assert len(starting.pids) == 2 and starting.running() == []
        assert not sup._pid_path(server_id).exists() and not sup.is_restarting(server_id)
    finally:
        starting.end()


async def test_a_start_beside_a_finishing_stop_keeps_its_own_process(sup, tmp_path, monkeypatch):
    """The old process has ended and the stop hasn't seen it yet: the new process is not the one being stopped."""
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, "health check")
    starting.go_on.set()
    ended, noticed = asyncio.Event(), asyncio.Event()

    async def slow_to_notice(pid, _seconds):
        await _until(lambda: sup._process_exited(pid))
        ended.set()
        await noticed.wait()
        return True

    monkeypatch.setattr(sup, "_await_exit", slow_to_notice)
    try:
        assert (await sup.start_server({"server_id": server_id}))["ok"] is True
        starting.go_on.clear()
        stop = asyncio.create_task(sup.stop_server({"server_id": server_id}))
        await asyncio.wait_for(ended.wait(), 5)
        start = asyncio.create_task(sup.start_server({"server_id": server_id}))
        await asyncio.wait_for(starting.reached.wait(), 5)
        noticed.set()
        assert (await stop)["ok"] is True
        starting.go_on.set()

        assert (await start)["ok"] is True
        assert starting.running() == [starting.pids[1]] and sup._read_pid(server_id) == starting.pids[1]
        assert starting.key_calls == 2
        assert sup._life[server_id].unwatch is not None and not sup._life[server_id].stopping
    finally:
        starting.end()


async def test_a_start_that_finishes_before_that_stop_keeps_its_watch(sup, tmp_path, monkeypatch):
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, "nowhere")
    ended, noticed = asyncio.Event(), asyncio.Event()

    async def slow_to_notice(pid, _seconds):
        await _until(lambda: sup._process_exited(pid))
        ended.set()
        await noticed.wait()
        return True

    monkeypatch.setattr(sup, "_await_exit", slow_to_notice)
    try:
        assert (await sup.start_server({"server_id": server_id}))["ok"] is True
        stop = asyncio.create_task(sup.stop_server({"server_id": server_id}))
        await asyncio.wait_for(ended.wait(), 5)
        assert (await sup.start_server({"server_id": server_id}))["ok"] is True
        noticed.set()
        assert (await stop)["ok"] is True

        assert starting.running() == [starting.pids[1]]
        assert sup._life[server_id].unwatch is not None
    finally:
        starting.end()


@pytest.mark.parametrize("held_at", ["health check", "key call"])
@pytest.mark.parametrize("then", ["stop", "remove"])
async def test_a_stopped_start_leaves_the_next_starts_record(sup, tmp_path, monkeypatch, then, held_at):
    """Start, Stop, Start: the first start ends last, and the running server must still be stoppable."""
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, held_at)
    try:
        async with _client() as client:
            first = asyncio.create_task(client.post(f"{ROUTE}/{server_id}/lifecycle/start"))
            await asyncio.wait_for(starting.reached.wait(), 5)
            assert (await client.post(f"{ROUTE}/{server_id}/lifecycle/stop")).json()["ok"] is True
            second = asyncio.create_task(client.post(f"{ROUTE}/{server_id}/lifecycle/start"))
            await _until(lambda: len(starting.pids) == 2 and sup._read_pid(server_id) == starting.pids[1])
            starting.go_on.set()
            assert (await first).json()["ok"] is False
            assert (await second).json()["ok"] is True
            assert sup._read_pid(server_id) == starting.pids[1]

            ended = await (
                client.post(f"{ROUTE}/{server_id}/lifecycle/stop") if then == "stop"
                else client.delete(f"{ROUTE}/{server_id}")
            )
        assert ended.status_code == 200, ended.text
        assert starting.running() == []
    finally:
        starting.end()


async def test_a_stop_that_fails_leaves_a_server_that_was_told_to_ask_for_its_key(sup, tmp_path, monkeypatch):
    server_id = await _own_server(tmp_path)
    starting = Starting(sup, monkeypatch, "health check")
    gave_up = asyncio.Event()

    async def never_ends(_pid, _seconds):
        await gave_up.wait()
        return False

    try:
        with monkeypatch.context() as unstoppable:
            unstoppable.setattr(sup.os, "kill", lambda _pid, _sig: None)
            unstoppable.setattr(sup, "_await_exit", never_ends)
            unstoppable.setattr(sup, "_process_exited", lambda _pid: False)
            start = asyncio.create_task(sup.start_server({"server_id": server_id}))
            await asyncio.wait_for(starting.reached.wait(), 5)
            stop = asyncio.create_task(sup.stop_server({"server_id": server_id}))
            await asyncio.sleep(0.3)
            starting.go_on.set()
            started = await start
            gave_up.set()
            assert (await stop)["ok"] is False
        assert started["ok"] is False
        assert starting.running() == starting.pids and starting.key_calls == 1
        assert not sup.process.asked_to_end(starting.pids[0])  # a later exit is a crash again
    finally:
        starting.end()
