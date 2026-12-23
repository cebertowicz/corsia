"""Write the server's log lines on one thread, so a slow disk never holds up the code that logs.

A log line used to be written by whichever thread logged it, the event loop included, under the
handler's lock. While the disk stalled, the whole server waited for that one line.

``around`` runs ``start`` when the server starts and ``stop`` when it has shut down. Between them,
``write_line`` puts the line on a queue and one thread writes it. Before, after, and in every
process that never calls ``start`` (the CLI, scripts, pool children), a line is written directly.
``stop`` returns once every queued line is written, so a normal quit or restart loses none, and a
line logged while it waits is queued behind them. A process killed outright loses the lines still
queued. Crash and stall stack dumps do not come through here: they go straight to stderr.

No caller ever waits for the thread, and there is no lock here: a caller holds its log handler's
lock, and garbage collection can run a finalizer that logs on any thread, this one included, so a
wait or a lock could deadlock. ``SimpleQueue.put`` is safe to call from a finalizer.

The queue has no limit: while the disk is stalled, lines wait in memory.
"""

from __future__ import annotations

import atexit
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from queue import Empty, SimpleQueue
from typing import Any, TextIO

from infra import service_log_rotation


def _write(stream: TextIO, text: str) -> None:
    stream.write(text)
    stream.flush()


class _Writer:
    """One queue and the one thread that empties it."""

    def __init__(self) -> None:
        self._lines: SimpleQueue[tuple[TextIO, str] | None] = SimpleQueue()
        self._done = False
        self._lost, self._reason = 0, ""
        self._thread = threading.Thread(target=self._run, name="service-log-writer", daemon=True)
        self._thread.start()

    def put(self, stream: TextIO, text: str) -> bool:
        """Queue one line. If the thread is done, write what is queued, this line included, and return False.

        The line is queued before ``_done`` is read, and the thread empties the queue once more
        after setting it, so one of the two always writes the line.
        """
        self._lines.put((stream, text))
        if not self._done:
            return True
        for line in self._queued():
            _write(*line)
        return False

    def close(self) -> None:
        """Return when every queued line is written."""
        self._lines.put(None)
        self._thread.join()

    def _queued(self) -> Iterator[tuple[TextIO, str]]:
        with suppress(Empty):
            while True:
                if (line := self._lines.get_nowait()) is not None:
                    yield line

    def _run(self) -> None:
        while (line := self._lines.get()) is not None:
            self._write_line(*line)
        for done in (False, True):
            self._done = done
            for line in self._queued():
                self._write_line(*line)

    def _write_line(self, stream: TextIO, text: str) -> None:
        """Write one line and run the size check. A failure is reported, never raised: it would end the thread."""
        try:
            if self._lost:
                _write(stream, f"service log: {self._lost} earlier write(s) failed, the last with "
                               f"{self._reason}; lines may be missing\n")
                self._lost = 0
            _write(stream, text)
        except Exception as error:  # a full disk or a closed stream: said before the next line that can be written
            self._lost, self._reason = self._lost + 1, f"{type(error).__name__}: {error}"
            return
        try:
            service_log_rotation.check()
        except Exception:
            with suppress(Exception):  # the log itself cannot be written, which the next line reports
                _write(stream, f"service log: the size check failed\n{traceback.format_exc()}")


_writer: _Writer | None = None


def write_line(stream: TextIO, text: str) -> bool:
    """Queue ``text`` for ``stream``, or write it now when no writer runs; True if written now."""
    writer = _writer
    if writer is not None:
        return not writer.put(stream, text)
    _write(stream, text)
    return True


def start() -> None:
    """Start writing log lines on the writer thread. Idempotent."""
    global _writer
    if _writer is None:
        _writer = _Writer()
        atexit.register(stop)  # for an exit that skips the server's own shutdown


def stop() -> None:
    """Write every queued line, then go back to direct writes. Idempotent."""
    global _writer
    writer = _writer
    if writer is None:
        return
    writer.close()
    _writer = None
    atexit.unregister(stop)


def around(lifespan: Callable[[Any], AbstractAsyncContextManager[None]]):
    """The app's ``lifespan`` with its log lines written by the writer thread.

    The writer is outermost and stops last, however startup or shutdown ends: Uvicorn then ends
    the process with the signal it was sent, which runs no exit handlers.
    """

    @asynccontextmanager
    async def served(app: Any):
        start()
        try:
            async with lifespan(app):
                yield
        finally:
            stop()

    return served


class LogStream:
    """The stream a standard-library log handler writes to, in place of stdout or stderr."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        write_line(self._stream, text)
        return len(text)

    def flush(self) -> None:
        """Nothing to do: every line is flushed as it is written."""

    def isatty(self) -> bool:
        return self._stream.isatty()
