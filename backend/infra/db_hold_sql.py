"""Temporary: the SQLite calls a write hold's thread makes on the holding connection.

Splits a slow hold's wall time into time inside those calls and time between them. Part of the
slow write-hold diagnosis in ``infra.database`` and deleted with it. Only durations and a
statement's first keyword are kept: never statement text, parameters or rows.
"""
from __future__ import annotations

import functools
import re
import threading
import time

from infra.db_row_count import CountingCursor

_FIRST_WORD = re.compile(r"\s*([A-Za-z]+)")
_KEYWORDS = frozenset("SELECT INSERT UPDATE DELETE".split())


class SqlCalls:
    """One hold's calls. Only the thread that opened the hold is counted."""

    def __init__(self, started: float) -> None:
        self.thread = threading.get_ident()
        self.count, self.seconds = 0, 0.0
        self.longest, self.keyword = -1.0, "OTHER"
        self.gap, self._idle_since = 0.0, started
        self.running = False  # a call made from inside another is part of the outer one

    def start(self) -> float:
        self.running = True
        started = time.monotonic()
        self.gap = max(self.gap, started - self._idle_since)
        return started

    def stop(self, started: float, sql: object) -> None:
        self._idle_since = time.monotonic()
        elapsed = self._idle_since - started
        self.count, self.seconds, self.running = self.count + 1, self.seconds + elapsed, False
        if elapsed > self.longest:
            word = _FIRST_WORD.match(sql) if isinstance(sql, str) else None
            keyword = word[1].upper() if word else ""
            self.longest, self.keyword = elapsed, keyword if keyword in _KEYWORDS else "OTHER"

    def commit_began(self, started: float) -> None:
        """A gap ends where COMMIT starts; COMMIT has its own span."""
        self.gap = max(self.gap, started - self._idle_since)

    def commit_ended(self, ended: float) -> None:
        """What follows COMMIT is a gap of its own: after one that failed, the rollback."""
        self._idle_since = ended

    def finish(self) -> None:
        """The last gap runs to the hold's end."""
        self.gap = max(self.gap, time.monotonic() - self._idle_since)

    def format(self) -> str:
        longest = f" sql_max={self.longest:.3f}s:{self.keyword}" if self.count else ""
        return f"{longest} gap_max={self.gap:.3f}s"


class TimedCursor(CountingCursor):
    """The cursor a pooled connection hands out while it holds a write transaction.

    Reads outside a hold keep ``CountingCursor``, so they pay nothing per row. The hold is
    looked up at every call: a cursor that outlives its hold is no longer timed.
    """

    _sql: object = None

    def _timed(self, call, *args):
        calls = self.connection.sql_calls  # type: ignore[attr-defined]  # only pooled connections make these
        if calls is None or calls.thread != threading.get_ident() or calls.running:
            return call(*args)
        started = calls.start()
        try:
            return call(*args)
        finally:
            calls.stop(started, self._sql)

    def execute(self, sql, parameters=(), /):
        self._sql = sql
        return self._timed(super().execute, sql, parameters)

    def executemany(self, sql, parameters, /):
        self._sql = sql
        return self._timed(super().executemany, sql, parameters)

    def executescript(self, script, /):
        self._sql = script
        return self._timed(super().executescript, script)

    def fetchone(self):
        return self._timed(super().fetchone)

    def fetchmany(self, size=None):
        return self._timed(super().fetchmany, size)

    def fetchall(self):
        return self._timed(super().fetchall)

    def __next__(self):
        return self._timed(super().__next__)


@functools.cache
def timed(factory: type[CountingCursor]) -> type[CountingCursor]:
    """``factory`` with its calls timed, keeping whatever a subclass of the counting cursor adds."""
    return TimedCursor if factory is CountingCursor else type(f"Timed{factory.__name__}", (factory, TimedCursor), {})
