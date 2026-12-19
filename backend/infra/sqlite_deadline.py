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

So whoever awaits the read also holds a :class:`Deadline`. Its event loop schedules the
interrupt for the deadline itself, which stops the statement running when the deadline
passes, however long that statement's steps take. An interrupt that lands between two
statements is a no-op in SQLite, so the next statement keeps that one window of checks and
then the reader's own deadline check, as before.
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


class Deadline:
    """One read's wall-clock deadline, held by whoever awaits it.

    The reading side binds its connection with :meth:`hold` and lets go with :meth:`release`
    before it closes. The awaiting side calls :meth:`interrupt` from its own event loop when
    the deadline passes.

    The lock is what makes interrupting safe. CPython's ``Connection.interrupt`` checks that
    the connection is open and then calls ``sqlite3_interrupt`` on it with no lock of its own
    (``Modules/_sqlite/connection.c``, CPython 3.14), and in a free-threaded build the read's
    close can run between those two. :meth:`release` takes this lock before the connection
    closes and :meth:`interrupt` holds it across the call, so the two cannot overlap.
    """

    def __init__(self, seconds: float) -> None:
        self.expires_at = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None

    @property
    def expired(self) -> bool:
        """Whether this read's window has already gone, before it did any of its work."""
        return time.monotonic() >= self.expires_at

    def hold(self, db: sqlite3.Connection) -> None:
        """Check this deadline inside ``db`` until :meth:`release` lets the connection go.

        A read can reach this after its deadline passed, because the awaiting side arms the
        interrupt before the pool thread picks the job up. Such an interrupt finds no
        connection, so a caller reads :attr:`expired` here and does no work at all.
        """
        with self._lock:
            self._db = db
        stop_at(db, self.expires_at)

    def release(self) -> None:
        """Let go of the connection before it closes: no later interrupt can touch it."""
        with self._lock:
            self._db = None

    def interrupt(self) -> None:
        """Stop the bound connection's running statement, if the read still holds one."""
        with self._lock:
            if self._db is not None:
                self._db.interrupt()


@asynccontextmanager
async def interrupt_at(seconds: float) -> AsyncIterator[Deadline]:
    """Give a read awaiting on this event loop a deadline the loop can enforce.

    The loop's own timer fires the interrupt; no thread is started. Leave the block as soon
    as the read answers, so no timer outlives the read it belongs to.
    """
    deadline = Deadline(seconds)
    loop = asyncio.get_running_loop()
    timer = loop.call_later(max(deadline.expires_at - time.monotonic(), 0.0), deadline.interrupt)
    try:
        yield deadline
    finally:
        timer.cancel()
