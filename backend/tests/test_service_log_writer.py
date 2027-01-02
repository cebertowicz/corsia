"""The server's log lines are written by one thread, so a stalled disk never holds up a caller."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from infra import service_log_rotation, service_log_writer
from infra.log_locals import _stderr_sink

BACKEND = Path(__file__).resolve().parents[1]
WAIT = 10


class _StalledStream(io.StringIO):
    """A stream whose writes wait, as they do while the disk is stalled, until ``release``."""

    def __init__(self) -> None:
        super().__init__()
        self.entered, self.release = threading.Event(), threading.Event()

    def write(self, text: str) -> int:
        self.entered.set()
        assert self.release.wait(WAIT)
        return super().write(text)


@pytest.fixture
def running():
    service_log_writer.stop()
    service_log_writer.start()
    yield
    service_log_writer.stop()


def _handler(stream) -> logging.Logger:
    logger = logging.Logger("writer-test")
    logger.addHandler(logging.StreamHandler(service_log_writer.LogStream(stream)))
    return logger


def test_a_stalled_write_holds_up_no_caller_and_loses_no_line(running) -> None:
    stream = _StalledStream()
    sink, logger = _stderr_sink(stream), _handler(stream)
    logged = threading.Event()

    def log() -> None:
        sink("loguru 1\n")
        logger.warning("standard 2")
        sink("loguru 3\n")
        logged.set()

    threading.Thread(target=log, daemon=True).start()
    try:
        assert stream.entered.wait(WAIT)
        assert logged.wait(WAIT), "a caller waited for the stalled write"
        assert stream.getvalue() == ""
    finally:
        stream.release.set()
    service_log_writer.stop()
    assert stream.getvalue() == "loguru 1\nstandard 2\nloguru 3\n"


def test_stop_waits_for_queued_lines_and_a_later_line_waits_for_nobody(running) -> None:
    stream = _StalledStream()
    for index in range(50):
        service_log_writer.write_line(stream, f"{index}\n")
    stopping = threading.Thread(target=service_log_writer.stop)
    stopping.start()
    stopping.join(0.2)
    assert stopping.is_alive()
    late = threading.Thread(target=service_log_writer.write_line, args=(stream, "late\n"))
    late.start()
    late.join(WAIT)
    assert not late.is_alive(), "a caller waited for the writer thread"
    assert stopping.is_alive() and stream.getvalue() == ""
    stream.release.set()
    stopping.join(WAIT)
    assert stream.getvalue().split() == [*map(str, range(50)), "late"]


def test_a_finalizer_that_logs_on_the_writer_thread_cannot_deadlock_a_stop(running) -> None:
    """Garbage collection may run a finalizer inside a write; here the write itself logs."""

    class Finalizes(_StalledStream):
        def write(self, text: str) -> int:
            written = super().write(text)
            if text == "first\n":
                logger.warning("finalizer")
            return written

    stream = Finalizes()
    logger = _handler(stream)
    logger.warning("first")
    assert stream.entered.wait(WAIT)
    stopping = threading.Thread(target=service_log_writer.stop, daemon=True)
    stopping.start()
    stopping.join(0.2)
    threading.Thread(target=logger.warning, args=("late",), daemon=True).start()
    time.sleep(0.2)  # the late caller is inside its handler, holding the handler's lock if it waits
    stream.release.set()
    stopping.join(WAIT)
    assert not stopping.is_alive(), "the stop waits for a thread that waits for it"
    assert stream.getvalue().split() == ["first", "late", "finalizer"]


def test_a_line_logged_just_as_the_writer_finishes_is_written_once(monkeypatch) -> None:
    writer, stream = service_log_writer._Writer(), io.StringIO()
    writer.close()
    monkeypatch.setattr(service_log_writer, "_writer", writer)  # done, and not yet cleared by stop()
    assert service_log_writer.write_line(stream, "late\n") is True
    assert stream.getvalue() == "late\n"


def test_lines_logged_from_many_threads_across_a_stop_each_appear_once(running) -> None:
    stream, lock = io.StringIO(), threading.Lock()

    class Locked:  # after the stop, each handler's own lock guards its stream; here one does
        def write(self, text: str) -> int:
            with lock:
                return stream.write(text)

        def flush(self) -> None:
            pass

    target, begun = Locked(), threading.Barrier(9)

    def log(name: int) -> None:
        begun.wait(WAIT)
        for index in range(500):
            service_log_writer.write_line(target, f"{name}-{index}\n")

    threads = [threading.Thread(target=log, args=(name,)) for name in range(8)]
    for thread in threads:
        thread.start()
    begun.wait(WAIT)
    service_log_writer.stop()
    for thread in threads:
        thread.join(WAIT)
    assert sorted(stream.getvalue().split()) == sorted(f"{name}-{i}" for name in range(8) for i in range(500))


def test_the_size_check_runs_on_the_writer_thread_only(running, monkeypatch) -> None:
    checked = []
    monkeypatch.setattr(service_log_rotation, "check", lambda: checked.append(threading.current_thread().name))
    sink = _stderr_sink(io.StringIO())
    sink("queued\n")
    service_log_writer.stop()
    assert checked == ["service-log-writer"]
    sink("direct\n")
    assert checked == ["service-log-writer", threading.current_thread().name]


def test_a_failed_write_is_reported_with_its_reason_and_does_not_end_the_writer(running) -> None:
    class Full(io.StringIO):
        failures = 2

        def write(self, text: str) -> int:
            if self.failures:
                self.failures -= 1
                raise OSError(28, "No space left on device")
            return super().write(text)

    stream = Full()
    for text in ("lost\n", "lost\n", "kept\n", "kept\n"):
        service_log_writer.write_line(stream, text)
    service_log_writer.stop()
    assert stream.getvalue() == (
        "service log: 2 earlier write(s) failed, the last with OSError: [Errno 28] No space left on device; "
        "lines may be missing\nkept\nkept\n"
    )


def test_a_failed_size_check_is_reported_as_itself_not_as_a_lost_line(running, monkeypatch) -> None:
    def broken() -> None:
        raise ValueError("bad state")

    monkeypatch.setattr(service_log_rotation, "check", broken)
    stream = io.StringIO()
    service_log_writer.write_line(stream, "kept\n")
    service_log_writer.stop()
    first, second, *rest = stream.getvalue().splitlines()
    assert (first, second, rest[-1]) == ("kept", "service log: the size check failed", "ValueError: bad state")
    assert any("in broken" in line for line in rest)


@pytest.mark.parametrize("fails_in", [None, "startup", "shutdown"])
def test_the_writer_runs_for_the_life_of_the_server_however_it_ends(fails_in) -> None:
    service_log_writer.stop()
    seen = []

    @asynccontextmanager
    async def lifespan(_app):
        seen.append(service_log_writer._writer is not None)
        if fails_in == "startup":
            raise RuntimeError(fails_in)
        yield
        seen.append(service_log_writer._writer is not None)
        if fails_in == "shutdown":
            raise RuntimeError(fails_in)

    async def serve() -> None:
        async with service_log_writer.around(lifespan)(None):
            pass

    if fails_in is None:
        asyncio.run(serve())
    else:
        with pytest.raises(RuntimeError, match=fails_in):
            asyncio.run(serve())
    assert all(seen) and seen
    assert service_log_writer._writer is None


def _status(port: int, path: str) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=WAIT) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


# How the launch scripts start the server, and what ``python main.py`` does (its port is fixed).
_CLI = ["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port"]
_DIRECT = ["-c", "import sys, uvicorn, main; "
                 "uvicorn.run(main.app, host='127.0.0.1', port=int(sys.argv[1]), log_config=main.LOG_CONFIG)"]


@pytest.mark.parametrize("command", [_CLI, _DIRECT], ids=["cli", "direct"])
def test_a_real_server_answers_while_its_log_cannot_be_written_and_quits_with_every_line(tmp_path, command) -> None:
    """The log goes to a pipe nobody empties for a while, which blocks a write as a stalled disk does."""
    (tmp_path / "workspace").mkdir()
    env = {**os.environ, "CORSIA_WORKSPACE": str(tmp_path / "workspace"), "CORSIA_STATE_DIR": str(tmp_path / "state"),
           "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1"}
    # Port 0: the server takes a free port itself and logs which, so no other process can answer for it.
    process = subprocess.Popen(
        [sys.executable, *command, "0"],
        cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    # Replaced, never resized: without the GIL, a bytearray can't grow while the loop below copies it.
    output, emptied = b"", threading.Event()
    emptied.set()

    def read() -> None:
        nonlocal output
        while emptied.wait(60) and (chunk := os.read(process.stdout.fileno(), 65536)):
            output += chunk

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 45
        while not (listening := re.search(rb"Uvicorn running on http://127\.0\.0\.1:(\d+) ", output)):
            assert process.poll() is None, "the server exited before it was ready"
            assert time.monotonic() < deadline, "the server did not become ready"
            time.sleep(0.2)
        port = int(listening[1])
        assert _status(port, "/api/health") == 200
        emptied.clear()
        for index in range(100):  # 200 KB of access lines; the pipe holds 64 KB
            assert _status(port, f"/api/missing-{index}-{'x' * 2000}") in (401, 403, 404)
        emptied.set()
        process.terminate()
        process.wait(30)
        reader.join(WAIT)
    finally:
        emptied.set()
        process.kill()
        process.wait(WAIT)
    lines = output.decode().splitlines()
    assert [sum(f"/api/missing-{index}-" in line for line in lines) for index in range(100)] == [1] * 100
    ending = [line.split(" - ", 1)[-1] for line in lines[-2:]]
    assert ending == ["Application shutdown complete.", f"Finished server process [{process.pid}]"]


_EXIT_SCRIPT = """
import os, sys, threading, time
from infra import service_log_writer

class Slow:
    def write(self, text):
        time.sleep(0.01)
        return os.write(1, text.encode())
    def flush(self):
        pass

if sys.argv[1] == "server":
    service_log_writer.start()
else:
    assert service_log_writer.write_line(Slow(), "") is True
for index in range(50):
    service_log_writer.write_line(Slow(), f"{index}\\n")
if sys.argv[1] == "server":
    sys.exit(3)
assert not [t for t in threading.enumerate() if t.name == "service-log-writer"]
"""


@pytest.mark.parametrize("kind, code", [("server", 3), ("command", 0)])
def test_an_exit_that_skips_the_shutdown_still_writes_every_line(tmp_path, kind, code) -> None:
    """A server that exits early writes its queue first; a command never starts the thread."""
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "CORSIA_WORKSPACE": str(tmp_path),
           "CORSIA_STATE_DIR": str(tmp_path / "state"), "CORSIA_TEST_MODE": "1"}
    result = subprocess.run([sys.executable, "-c", _EXIT_SCRIPT, kind], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == code, result.stderr
    assert result.stdout.split() == [str(index) for index in range(50)]
