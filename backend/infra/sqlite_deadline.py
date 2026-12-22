"""Stop a read-only SQLite read once its wall-clock deadline passes.

Two halves, because a check inside SQLite cannot bound a read's wall time on its own.

``stop_at`` sets SQLite's progress handler, which runs inside the VM every
``DEADLINE_CHECK_STEPS`` steps. Each call is Python, so it waits for the GIL; while other
server threads hold it, a wait can last a whole switch interval (5 ms). Checked every 1,000
steps (about 19,000 checks a second), a read's time grew with how busy the server was rather
than with its query, and reads timed out on a busy server (#2872, fixed by #2873). A million
steps does keep a busy server's cost to a few percent -- but a million steps is about 100,000
scanned rows, so the handler alone lets a read run for as long as those rows take to read,
which is seconds when their pages are not in memory (#4049).

So whoever awaits the read also holds a :class:`Deadline`. The read starts its own window
when it begins in its pool thread, before it opens its connection -- time waiting for a
thread counts against nothing, exactly as before -- and asks the awaiting side's event loop
to arm the interrupt then. When the window goes, the loop calls ``Connection.interrupt()``
on the read's connection, which stops the statement that is running at that moment, however
long that statement's steps take. No thread is started.

An interrupt that lands while the reader is in Python between two statements is a no-op in
SQLite, so the interrupt alone cannot bound the gap: a statement started after the window
went would run with only the next VM-step window (the review at e8c81ce7 reproduced a
statement that ran 14.5 s this way). A read therefore opens its connection as a
:class:`DeadlineConnection`: the connection subclass checks the deadline before every
statement starts, so a statement whose window has already gone never begins. Both checks
answer the same way: the running statement raises what ``sqlite3_interrupt`` raises, and a
statement that would start late raises :class:`DeadlineExpired`, which each read names
explicitly and maps to the timeout result it already answers with.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

DEADLINE_CHECK_STEPS = 1_000_000


def stop_at(db: sqlite3.Connection, deadline: float) -> None:
    """Interrupt ``db``'s running statement once ``time.monotonic()`` reaches ``deadline``."""
    db.set_progress_handler(lambda: 1 if time.monotonic() >= deadline else 0, DEADLINE_CHECK_STEPS)


class DeadlineExpired(sqlite3.OperationalError):
    """A statement would have started after the read's window had already gone.

    A ``sqlite3.OperationalError`` on purpose, so it travels the same error handling as what
    ``sqlite3_interrupt`` raises; each read names it explicitly and answers its own timeout.
    """

    def __init__(self) -> None:
        super().__init__("interrupted: the read's deadline passed before this statement began")


class DeadlineConnection(sqlite3.Connection):
    """A read connection whose every statement checks the deadline before it starts.

    SQLite drops an interrupt that lands between two statements, so the check cannot live
    only inside the interrupt. This subclass puts the deadline check at the one choke point
    every statement of these reads passes through -- every statement call the audit metric
    readers make, the checkpoint queries, and the log read goes through
    ``Connection.execute`` or ``Connection.cursor``, none through ``executemany``,
    ``executescript`` or a cursor held past its check. The reader binds
    :attr:`deadline` when it holds the connection, before its first statement.
    """

    deadline: Deadline | None = None

    def _check_deadline(self) -> None:
        deadline = self.deadline
        if deadline is not None and time.monotonic() >= deadline.expires_at:
            raise DeadlineExpired()

    def execute(self, *args, **kwargs):
        self._check_deadline()
        return super().execute(*args, **kwargs)

    def cursor(self, *args, **kwargs):
        self._check_deadline()
        return super().cursor(*args, **kwargs)


class Deadline:
    """One read's wall-clock deadline, held by whoever awaits it.

    The awaiting side creates it (usually through :func:`interrupt_at`) and binds its event
    loop. The reading side then starts the window with :meth:`begin` where the read begins,
    binds its connection with :meth:`hold`, and lets go with :meth:`release` before it
    closes. The loop calls :meth:`interrupt` when the deadline passes.

    The lock is what makes interrupting safe. CPython's ``Connection.interrupt`` checks that
    the connection is open and then calls ``sqlite3_interrupt`` on it with no lock of its own
    (``Modules/_sqlite/connection.c``, CPython 3.14), and in a free-threaded build the read's
    close can run between those two. :meth:`release` takes this lock before the connection
    closes and :meth:`interrupt` holds it across the call, so the two cannot overlap.
    """

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._expires_at: float | None = None
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._closed = False

    @property
    def expires_at(self) -> float:
        """When this read's window goes. Defined once the read has begun (:meth:`begin`)."""
        if self._expires_at is None:
            raise RuntimeError("the deadline's window has not begun: the read must call begin()")
        return self._expires_at

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Name the awaiting side's loop; the interrupt timer is armed there when the read begins."""
        self._loop = loop

    def begin(self) -> None:
        """Start this read's window, on the reading thread, before the read opens its work.

        The window starts here rather than when the awaiting side asked: time the read spends
        waiting for a pool thread counts against nothing, exactly as before the deadline
        belonged to the caller. The interrupt timer is armed from here, on the awaiting
        side's loop, so it can only fire once the read exists.
        """
        self._expires_at = time.monotonic() + self._seconds
        loop = self._loop
        if loop is not None and not self._closed:
            try:
                loop.call_soon_threadsafe(self._arm)
            except RuntimeError:
                pass  # the loop is closed already; nobody is awaiting this read any more

    def _arm(self) -> None:
        """Arm the interrupt timer. Runs on the awaiting side's loop."""
        if self._closed or self._expires_at is None or self._loop is None:
            return
        delay = max(self._expires_at - time.monotonic(), 0.0)
        self._timer = self._loop.call_later(delay, self.interrupt)

    def hold(self, db: sqlite3.Connection) -> None:
        """Bind the read's connection: an interrupt now stops its running statement until released.

        A connection opened as a :class:`DeadlineConnection` takes this deadline with it, so
        the per-statement check runs its window from here. A read that never called
        :meth:`begin` starts its window here, keeping ``hold`` usable on its own.
        """
        if isinstance(db, DeadlineConnection):
            db.deadline = self
        if self._expires_at is None:
            self.begin()
        with self._lock:
            self._db = db
        stop_at(db, self.expires_at)

    def release(self) -> None:
        """Let go of the connection before it closes: no later interrupt can touch it.

        The interrupt timer, if one is still armed, is cancelled: no timer outlives the read
        it belongs to.
        """
        with self._lock:
            self._db = None
        self._disarm()

    def disarm(self) -> None:
        """The awaiting side has left: no timer for this deadline is armed any more.

        A read that has not begun yet arms none either: it keeps only the checks inside
        SQLite's VM, exactly as before this deadline existed.
        """
        self._closed = True
        self._disarm()

    def _disarm(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            # Scheduled behind any pending arm, so the two run in order on the loop and the
            # timer is cancelled whichever order the read and the awaiter reached this in.
            loop.call_soon_threadsafe(self._cancel)
        except RuntimeError:
            pass  # the loop is closed already; its timers can no longer fire

    def _cancel(self) -> None:
        """Cancel the armed timer. Runs on the awaiting side's loop."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def interrupt(self) -> None:
        """Stop the bound connection's running statement, if the read still holds one."""
        with self._lock:
            if self._db is not None:
                self._db.interrupt()


@asynccontextmanager
async def interrupt_at(seconds: float) -> AsyncIterator[Deadline]:
    """Give a read awaiting on this event loop a deadline the loop can enforce.

    The read starts its own window when it begins in its pool thread, and the loop arms the
    interrupt timer then; no thread is started. Leave the block as soon as the read answers,
    so no timer outlives the read it belongs to.
    """
    deadline = Deadline(seconds)
    deadline.bind_loop(asyncio.get_running_loop())
    try:
        yield deadline
    finally:
        deadline.disarm()