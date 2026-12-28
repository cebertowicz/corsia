"""A stop signal ends open tool calls, so nothing holds the shutdown (#4622).

Each test signals a real backend child while something is open, and reads what it left in
its database. ``stop_signal_fixture`` is that child.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest

from tests.stop_signal_fixture import THREAD, TOKEN, WORKER

_BACKEND = Path(__file__).resolve().parents[1]
_START_SECONDS = 60
# Only a guard: a held stop never ends, and a stop that is not held takes under a second.
_STOP_SECONDS = 20


class Backend:
    def __init__(self, case: str, root: Path) -> None:
        for name in ("workspace", "state"):
            (root / name).mkdir()
        self.log = root / "backend.log"
        env = {**os.environ, "CORSIA_WORKSPACE": str(root / "workspace"), "CORSIA_STATE_DIR": str(root / "state"),
               "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1", "PYTHONPATH": str(_BACKEND)}
        with self.log.open("w") as output:
            self.process = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("stop_signal_fixture.py")), case],
                cwd=_BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT,
            )

    def output(self) -> str:
        return self.log.read_text(errors="replace")

    def said(self, start: str) -> str:
        """Wait for a line that starts so; the rest of it."""
        deadline = time.monotonic() + _START_SECONDS
        while time.monotonic() < deadline:
            for line in self.output().splitlines():
                if line.startswith(start):
                    return line.removeprefix(start)
            assert self.process.poll() is None, self.output()[-4000:]
            time.sleep(0.02)
        raise AssertionError(f"no {start!r}: {self.output()[-4000:]}")

    def rows(self, sql: str) -> list[tuple]:
        db = sqlite3.connect(self.said_already("DB "))
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def said_already(self, start: str) -> str:
        return next(line.removeprefix(start) for line in self.output().splitlines() if line.startswith(start))


@pytest.fixture
def start(tmp_path):
    started: list[Backend] = []

    def run(case: str) -> Backend:
        started.append(Backend(case, tmp_path))
        started[0].said("READY")
        return started[0]

    yield run
    for backend in started:
        if backend.process.poll() is None:
            backend.process.kill()
        backend.process.wait(timeout=10)


async def _open(backend: Backend, method: str, path: str, opened_line: str = "OPEN", **kwargs):
    """Send one request and return once it is open; its client stays connected."""
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{backend.said_already('PORT ')}", timeout=None)
    request = asyncio.create_task(client.request(method, path, **kwargs))
    opened = asyncio.create_task(asyncio.to_thread(backend.said, opened_line))
    await asyncio.wait({request, opened}, return_when=asyncio.FIRST_COMPLETED)
    assert not request.done(), f"{request}: {backend.output()[-4000:]}"
    await opened
    return client, request


async def _signal_and_wait(backend: Backend, number: int, client, request) -> None:
    """Signal the backend and wait for it to exit with the client still connected."""
    backend.process.send_signal(number)
    await _exited(backend, client, request)


async def _exited(backend: Backend, client, request) -> None:
    try:
        await asyncio.to_thread(backend.process.wait, _STOP_SECONDS)
    except subprocess.TimeoutExpired:
        pytest.fail(f"the open request held the stop: {backend.output()[-4000:]}")
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        await client.aclose()


def _tool_call(**headers) -> dict:
    return {"headers": {"X-CORSIA-Tool-Token": TOKEN, **headers},
            "json": {"name": "bash", "arguments": {}, "invocation_id": "call", "provider_tool_call_id": "call"}}


def _next_start(backend: Backend, monkeypatch) -> list[tuple]:
    """Recover the stopped backend's database as the next start does; its recovery registrations."""
    import infra.database as database
    from infra.thread_recovery import recover_threads

    path = Path(backend.said_already("DB "))
    # A pooled connection may hold a deleted database that had this same path.
    database.shutdown_pool(lambda: monkeypatch.setattr(database, "DB_PATH", path))
    recover_threads(boot_epoch="next-boot", recovered_at="t9", successor_id=lambda thread: f"next-{thread}")
    return backend.rows("SELECT thread_id,turn_id,reason FROM restart_wake_registrations")


_TURNS = "SELECT id,status FROM active_turns ORDER BY turn_order,id"
_SECOND = "SELECT delivery_state,write_outcome,active_turn_id FROM messages WHERE id='second'"


@pytest.mark.asyncio
@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
async def test_an_open_tool_call_does_not_hold_the_stop(start, monkeypatch, number):
    backend = start("call")
    call = await _open(backend, "POST", f"/api/cc/_tool-bridge/{THREAD}", **_tool_call())
    await _signal_and_wait(backend, number, *call)

    assert "Application shutdown complete" in backend.output()
    # Neither the interrupted Turn nor the message behind it was ended by the stop.
    assert backend.rows(_TURNS) == [("open-turn", "running")]
    assert backend.rows(_SECOND) == [("queued", None, None)]
    assert _next_start(backend, monkeypatch) == [(THREAD, "open-turn", "restart_recovery")]
    assert backend.rows(_TURNS) == [("open-turn", "error"), (f"next-{THREAD}", "running")]
    assert backend.rows(_SECOND) == [("queued", None, f"next-{THREAD}")]


@pytest.mark.asyncio
async def test_a_result_waiting_on_a_checkpoint_does_not_hold_the_stop(start, monkeypatch):
    """The tool has returned; its call stays open until a checkpoint ends, and that one never would."""
    backend = start("checkpoint")
    call = await _open(backend, "POST", f"/api/cc/_tool-bridge/{THREAD}", **_tool_call())
    await _signal_and_wait(backend, signal.SIGTERM, *call)

    assert "Application shutdown complete" in backend.output()
    assert backend.rows("SELECT status FROM checkpoints") == [("cancelled",)]
    assert backend.rows(_TURNS) == [("open-turn", "running")]
    assert _next_start(backend, monkeypatch) == [(THREAD, "open-turn", "restart_recovery")]
    # The message queued behind the Turn runs once, in the one Turn the next start opens.
    assert backend.rows(_TURNS) == [("open-turn", "error"), (f"next-{THREAD}", "running")]
    assert backend.rows(_SECOND) == [("queued", None, f"next-{THREAD}")]


@pytest.mark.asyncio
async def test_an_open_fork_call_does_not_hold_the_stop(start):
    backend = start("fork")
    call = await _open(backend, "POST", f"/api/cc/_tool-bridge/{THREAD}", **_tool_call(**{"X-CORSIA-Fork-Id": "fork"}))
    await _signal_and_wait(backend, signal.SIGTERM, *call)
    assert "Application shutdown complete" in backend.output()


@pytest.mark.asyncio
async def test_a_persons_stop_in_progress_at_the_signal_still_ends_the_turn(start, monkeypatch):
    backend = start("stop")
    call = await _open(backend, "POST", "/__stop")
    await _signal_and_wait(backend, signal.SIGTERM, *call)

    assert backend.rows(_TURNS) == [("open-turn", "cancelled")]
    assert _next_start(backend, monkeypatch) == []
    # Only the message behind it runs.
    assert backend.rows(_TURNS) == [("open-turn", "cancelled"), (f"next-{THREAD}", "running")]
    assert backend.rows(_SECOND) == [("queued", None, f"next-{THREAD}")]


@pytest.mark.asyncio
async def test_a_worker_its_parent_was_stopping_at_the_signal_stays_stopped(start, monkeypatch):
    backend = start("delegate_stop")
    call = await _open(backend, "POST", f"/api/cc/_tool-bridge/{THREAD}", **_tool_call())
    await _signal_and_wait(backend, signal.SIGTERM, *call)

    assert sorted(backend.rows(_TURNS)) == [("open-turn", "running"), ("worker-turn", "cancelled")]
    # Only the parent, which nobody stopped, resumes.
    assert _next_start(backend, monkeypatch) == [(THREAD, "open-turn", "restart_recovery")]
    assert backend.rows(f"SELECT archived_reason FROM threads WHERE id='{WORKER}'") == [("stopped_by_delegator",)]


@pytest.mark.asyncio
async def test_a_second_sigint_still_forces_the_server_to_quit(start):
    """A request CORSIA does not own is not cut short, so the first signal waits for it."""
    backend = start("other")
    client, request = await _open(backend, "GET", "/__never", "HELD")
    backend.process.send_signal(signal.SIGINT)
    await asyncio.to_thread(backend.said, "INFO:     Waiting for connections to close")
    await _signal_and_wait(backend, signal.SIGINT, client, request)


@pytest.mark.asyncio
async def test_no_answer_is_built_on_a_call_the_stop_ended(start, monkeypatch):
    """Another request holds the stop open, long enough for the CLI to carry on without its tool."""
    backend = start("carry_on")
    held_client, held = await _open(backend, "GET", "/__never", "HELD")
    call = await _open(backend, "POST", f"/api/cc/_tool-bridge/{THREAD}", **_tool_call())
    backend.process.send_signal(signal.SIGTERM)
    await asyncio.to_thread(backend.said, "CLI ")
    assert backend.process.poll() is None  # still held open
    assert backend.rows(_TURNS) == [("open-turn", "running")]

    held.cancel()
    await asyncio.gather(held, return_exceptions=True)
    await held_client.aclose()
    await _exited(backend, *call)
    assert _next_start(backend, monkeypatch) == [(THREAD, "open-turn", "restart_recovery")]
