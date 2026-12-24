"""A read's deadline still stops a long query when checks are a million steps apart."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

import pytest

from infra.sqlite_deadline import (
    DEADLINE_CHECK_STEPS,
    Deadline,
    DeadlineConnection,
    DeadlineExpired,
    stop_at,
)

# Far more VM steps than any deadline in these tests allows: it never finishes on its own.
ENDLESS = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n"


def test_a_query_past_its_deadline_is_interrupted_soon_after():
    assert DEADLINE_CHECK_STEPS == 1_000_000
    with closing(sqlite3.connect(":memory:")) as db:
        start = time.monotonic()
        stop_at(db, start + 0.2)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            db.execute(ENDLESS).fetchone()
        # One check interval is about 50 ms at production speed; the bound leaves room for slow hosts.
        assert time.monotonic() - start < 5.0


def test_a_query_inside_its_deadline_finishes():
    with closing(sqlite3.connect(":memory:")) as db:
        stop_at(db, time.monotonic() + 60)
        bounded = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 200000) SELECT count(*) FROM n"
        assert db.execute(bounded).fetchone()[0] == 200000


def test_a_statement_that_starts_after_the_window_went_never_starts():
    """The per-statement check: a statement begun after the deadline raises before it runs."""
    deadline = Deadline(-1)
    with closing(sqlite3.connect(":memory:", factory=DeadlineConnection)) as db:
        deadline.hold(db)
        with pytest.raises(DeadlineExpired):
            db.execute("SELECT 1").fetchone()
        with pytest.raises(DeadlineExpired):
            db.cursor()


def test_an_interrupt_after_a_read_lets_go_never_touches_a_closed_connection():
    """The awaiting side may interrupt at any moment; the read's close must win the race.

    CPython's ``Connection.interrupt`` checks the connection is open and then interrupts it
    with no lock of its own, so an interrupt that lands after the close would interrupt a
    released handle. ``release`` takes the same lock as ``interrupt``, so this cannot happen.
    """
    deadline = Deadline(60)
    with closing(sqlite3.connect(":memory:")) as db:
        deadline.hold(db)
        deadline.release()
    deadline.interrupt()
    deadline.interrupt()


def test_a_read_is_interrupted_from_another_thread_when_its_deadline_passes():
    """#4049: the loop's timer stops the read however long one step takes.

    The steps here are inflated the way uncached page reads are: each row's Python call sleeps
    inside SQLite, so a million steps run far past the deadline and the in-VM checks alone
    cannot stop the read in time.
    """
    import threading

    deadline = Deadline(0.2)
    with closing(sqlite3.connect(":memory:")) as db:
        db.create_function("slow_row", 1, lambda value: (time.sleep(0.05), value)[1])
        rows = [(i,) for i in range(400)]  # twenty seconds of sleeping steps
        db.execute("CREATE TABLE slow (i INTEGER)")
        db.executemany("INSERT INTO slow VALUES (?)", rows)
        deadline.hold(db)
        starter = threading.Timer(0.2, deadline.interrupt)
        starter.start()
        started = time.monotonic()
        try:
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                db.execute("SELECT count(slow_row(i)) FROM slow").fetchone()
        finally:
            starter.cancel()
            deadline.release()
        assert time.monotonic() - started < 10, "hang guard: the interrupt never stopped the read"
