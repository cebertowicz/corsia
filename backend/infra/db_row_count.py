"""The rows a database job handed back, and the cursor that counts them.

One slow-request figure has to say how many rows the request's SQL took. The only
place that is true for every read is where a row leaves SQLite, so this module
holds that one hook: a pooled cursor adds each row its fetch verbs return to the
counter of the job that opened it. Statements that step without fetching - a
write, a PRAGMA, a SELECT nobody reads - add nothing, which is what makes the
figure the caller's rather than SQLite's.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterator

_local = threading.local()


def current_frame() -> list[int] | None:
    """The counter of the DB job running on this thread, or None outside one."""
    return getattr(_local, "rows", None)


@contextmanager
def row_counter(rows: list[int] | None = None) -> Iterator[list[int]]:
    """Open a row counter for the job on this thread, closing it as the job ends.

    ``rows`` lets the caller hold the total, which is how a timed job reports the
    rows of a run that raised before it could return anything.

    A nested job counts into its own counter and adds its total to the frame it
    ran inside when it closes, so nesting a read reports every row once: the inner
    job's own figure and the outer job's total.
    """
    outer = getattr(_local, "rows", None)
    if rows is None:
        rows = [0]
    _local.rows = rows
    try:
        yield rows
    finally:
        _local.rows = outer
        if outer is not None and outer is not rows:
            outer[0] += rows[0]


@contextmanager
def uncounted() -> Iterator[None]:
    """Drop the rows read inside this frame: work the platform does for itself.

    Opening a pooled connection reads two bookkeeping statements of its own
    (``PRAGMA page_size`` and ``PRAGMA database_list``, both in
    ``infra.db_wal_checkpoint.WalCheckpoint.configure``). Those rows belong to no
    read, so that measuring opens this frame and a job reports only its own SQL,
    whether or not its thread already had a connection. Unlike :func:`row_counter`
    the total is not handed to the enclosing frame on close: that is the whole
    point of it.
    """
    outer = getattr(_local, "rows", None)
    _local.rows = [0]  # a frame nobody reads: the rows land here and vanish
    try:
        yield
    finally:
        _local.rows = outer


def stop_counting(cursor: object) -> None:
    """Detach a cursor from its job's counter: whatever it hands back next is nobody's read."""
    detach = getattr(cursor, "stop_counting", None)
    if detach is not None:
        detach()


def packed_read_started(cursor: object) -> None:
    """Take the packed blob out of the count: it is not one of the caller's rows.

    A pair with :func:`packed_read_finished`, used by ``infra.packed_rows``, which
    steps a single JSON row and decodes the read's rows from it.
    """
    stop_counting(cursor)


def add_rows(count: int) -> None:
    """Add rows a read handed back without a counted fetch of its own.

    Outside a DB job there is no counter and this is quiet.
    """
    rows = current_frame()
    if rows is not None:
        rows[0] += count


def packed_read_finished(count: int) -> None:
    """Report the rows a packed read decoded, in place of the blob it stepped."""
    add_rows(count)


class CountingCursor(sqlite3.Cursor):
    """A pooled cursor that adds each row it hands back to its job's counter.

    Every pooled read comes through here, because ``execute``, ``executemany`` and
    ``executescript`` all take their cursor from the pooled connection. The counter
    is the one this thread's job opened when the cursor was created, so the rows
    count in the job that opened the read.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        super().__init__(connection)
        self._rows: list[int] | None = current_frame()

    def stop_counting(self) -> None:
        """Stop adding to the counter, for a fetch that hands back no row of the read."""
        self._rows = None

    def _add(self, count: int) -> None:
        if self._rows is not None:
            self._rows[0] += count

    def fetchall(self):
        rows = super().fetchall()
        self._add(len(rows))
        return rows

    def fetchone(self):
        row = super().fetchone()
        if row is not None:
            self._add(1)
        return row

    def fetchmany(self, size=None):
        rows = super().fetchmany() if size is None else super().fetchmany(size)
        self._add(len(rows))
        return rows

    def __next__(self):
        """Count the row this iteration actually hands over.

        Overridden instead of :meth:`__iter__` so the cursor stays its own iterator,
        as SQLite's is: ``iter(cursor) is cursor``, and a loop that stops early has
        taken exactly the rows it stepped, so the row after the last one it used is
        still there for a later fetch. StopIteration passes through untouched.
        """
        row = sqlite3.Cursor.__next__(self)
        rows = self._rows
        if rows is not None:
            rows[0] += 1
        return row
