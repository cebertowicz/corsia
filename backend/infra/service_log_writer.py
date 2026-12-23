"""Write the server's log lines on one thread, so a slow disk never holds up the code that logs.

A log line used to be written by whichever thread logged it, the event loop included, under the
handler's lock. While the disk stalled, the whole server waited for that one line.

``around`` runs ``start`` when the server starts and ``stop`` when it has shut down. Between them,
``write_line`` puts the line on a queue and one thread writes it. Before, after, and in every
process that never calls ``start`` (the CLI, scripts, pool children), a line is written directly.
``stop`` returns once every queued line is written, so a normal quit or restart loses none, and a
line logged while it waits is written after them. A process killed outright loses the lines still
queued. Crash and stall stack dumps do not come through here: they go straight to stderr.

The queue has no limit: while the disk is stalled, lines wait in memory.
"""

from __future__ import annotations

import atexit
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from queue import SimpleQueue
from typing import Any, TextIO

from infra import service_log_rotation


def _write(stream: TextIO, text: str) -> None:
    stream.write(text)
    stream.flush()


class _Writer:
    """One queue and the one thread that empties it."""

    def __init__(self) -> None:
        self._lines: SimpleQueue[tuple[TextIO, str] | None] = SimpleQueue()
        # Reentrant: garbage collection inside ``put`` can run a finalizer that logs.
        self._lock = threading.RLock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="service-log-writer", daemon=True)
        self._thread.start()

    def put(self, stream: TextIO, text: str) -> bool:
        """Queue one line. False once closed and emptied: the caller then writes it itself."""
        with self._lock:
            if not self._closed:
                self._lines.put((stream, text))
                return True
        self._join()
        return False

    def close(self) -> None:
        """Return when every queued line is written."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._lines.put(None)
        self._join()

    def _join(self) -> None:
        if threading.current_thread() is not self._thread:
            self._thread.join()

    def _run(self) -> None:
        failed = 0
        while (line := self._lines.get()) is not None:
            stream, text = line
            try:
                if failed:
                    _write(stream, f"service log: {failed} earlier write(s) failed; lines may be missing\n")
                    failed = 0
                _write(stream, text)
                service_log_rotation.check()
            except Exception:  # a full disk or a closed stream must not end the thread; reported above
                failed += 1


_writer: _Writer | None = None


def write_line(stream: TextIO, text: str) -> bool:
    """Queue ``text`` for ``stream``, or write it now when no writer runs; True if written now."""
    writer = _writer
    if writer is not None and writer.put(stream, text):
        return False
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
