"""The slow-hold line splits a hold into time inside SQLite calls and time between them.

As in ``test_db_hold_spans.py`` a fake clock drives every figure: time passes only where a test
says so, so no assertion depends on how long the machine really took.
"""
from __future__ import annotations

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

import infra.db_hold_spans as db_hold_spans
import infra.db_hold_sql as db_hold_sql
from infra import database
from infra.db_hold_sql import TimedCursor
from infra.db_row_count import CountingCursor


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def tick(self, value=0):
        """One second passes. Also the SQL function ``tick``, which returns its argument."""
        self.now += 1
        return value


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    for module in (database, db_hold_spans, db_hold_sql):
        monkeypatch.setattr(module, "time", clock)
    return clock


@pytest.fixture
def db(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sql.db")
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    database.close_thread_db()
    conn = database.get_db()
    conn.create_function("tick", -1, clock.tick)
    conn.execute("CREATE TABLE private_table (x)")
    conn.commit()
    yield conn
    database.close_thread_db()


def held(caplog, scope):
    return next(r.getMessage() for r in caplog.records
                if f"write transaction held: scope={scope} " in r.getMessage())


def fields(line):
    count, seconds = re.search(r" spans=\S*sql:(\d+)/([\d.]+)s", line).groups()
    longest, keyword = re.search(r" sql_max=([\d.]+)s:([A-Z]+) gap_max=", line).groups()
    gap = re.search(r" gap_max=([\d.]+)s$", line)[1]
    return int(count), float(seconds), float(longest), keyword, float(gap)


def test_slow_statement_is_named_in_sql(db, caplog):
    with database.write_transaction(None, scope="slow") as conn:
        conn.execute("INSERT INTO private_table VALUES (tick(?))", ("private-value",))
        conn.execute("SELECT 1")
    line = held(caplog, "slow")
    assert fields(line) == (2, 1.0, 1.0, "INSERT", 0.0)
    assert "private" not in line


def test_time_between_statements_is_a_gap(db, clock, caplog):
    with database.write_transaction(None, scope="gap") as conn:
        conn.execute("SELECT 1")
        clock.tick()
        clock.tick()
        conn.execute("SELECT 2")
    assert fields(held(caplog, "gap")) == (2, 0.0, 0.0, "SELECT", 2.0)


@pytest.mark.parametrize("fetch, calls", [
    (lambda cursor: [cursor.fetchone() for _ in range(3)], 4),
    (lambda cursor: cursor.fetchmany(3), 2),
    (lambda cursor: cursor.fetchall(), 2),
    (list, 5),
], ids=["fetchone", "fetchmany", "fetchall", "iteration"])
def test_fetch_time_counts(db, clock, caplog, fetch, calls):
    db.executemany("INSERT INTO private_table VALUES (?)", [(1,), (2,), (3,)])
    db.commit()
    with database.write_transaction(None, scope="fetch") as conn:
        cursor = conn.execute("SELECT CASE WHEN x > 1 THEN tick(x) ELSE x END FROM private_table ORDER BY rowid")
        assert clock.now == 0  # execute steps the first row only, so the two slow rows are stepped by the fetch
        assert [row[0] for row in fetch(cursor)] == [1, 2, 3]
    count, seconds, longest, keyword, gap = fields(held(caplog, "fetch"))
    assert (count, seconds, keyword, gap) == (calls, 2.0, "SELECT", 0.0)
    assert longest in (1.0, 2.0)


def test_commit_stays_out_of_sql_and_the_gap(db, clock, caplog, monkeypatch):
    commit = database.PooledConnection.commit

    def slow_commit(self):
        clock.tick()
        commit(self)

    with monkeypatch.context() as patch:
        patch.setattr(database.PooledConnection, "commit", slow_commit)
        with database.write_transaction(None, scope="slow_commit") as conn:
            conn.execute("SELECT 1")
    line = held(caplog, "slow_commit")
    assert fields(line) == (1, 0.0, 0.0, "SELECT", 0.0)
    assert "commit:1/1.000s" in line


def test_what_follows_a_failed_commit_is_a_gap(db, clock, caplog, monkeypatch):
    rollback = database.PooledConnection.rollback

    def failing_commit(self):
        clock.tick()
        raise sqlite3.OperationalError("disk I/O error")

    def slow_rollback(self):
        clock.tick()
        clock.tick()
        rollback(self)

    with monkeypatch.context() as patch:
        patch.setattr(database.PooledConnection, "commit", failing_commit)
        patch.setattr(database.PooledConnection, "rollback", slow_rollback)
        with pytest.raises(sqlite3.OperationalError):
            with database.write_transaction(None, scope="failed_commit") as conn:
                conn.execute("SELECT 1")
    line = held(caplog, "failed_commit")
    assert fields(line) == (1, 0.0, 0.0, "SELECT", 2.0)
    assert "commit:1/1.000s" in line
    assert db.sql_calls is None


def test_rolled_back_hold_runs_the_last_gap_to_its_end(db, clock, caplog):
    with pytest.raises(ValueError):
        with database.write_transaction(None, scope="rolled_back"):
            clock.tick()
            raise ValueError("rollback")
    line = held(caplog, "rolled_back")
    assert " spans=- " in line and "sql_max" not in line
    assert line.endswith(" gap_max=1.000s")
    assert db.sql_calls is None


def reads_as_usual(cursor):
    """No timing on any fetch: the methods a read calls are the counting cursor's own."""
    names = ("fetchone", "fetchmany", "fetchall", "__next__")
    return not isinstance(cursor, TimedCursor) and all(
        getattr(type(cursor), name) is getattr(CountingCursor, name) for name in names)


def test_only_a_cursor_made_inside_a_hold_is_timed(db, caplog):
    assert reads_as_usual(db.execute("SELECT 1"))
    before = db.cursor()
    with database.write_transaction(None, scope="cursors") as conn:
        inside = conn.execute("SELECT 1")
        assert isinstance(inside, TimedCursor)
        before.execute("SELECT tick()").fetchall()
    assert reads_as_usual(db.execute("SELECT 1"))
    assert db.sql_calls is None
    assert inside.fetchall()[0][0] == 1
    assert fields(held(caplog, "cursors")) == (1, 0.0, 0.0, "SELECT", 1.0)


def test_another_thread_on_the_holding_connection_is_not_counted(db, caplog):
    with database.write_transaction(None, scope="owner") as conn:
        conn.execute("SELECT 1")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(lambda: conn.execute("SELECT tick()").fetchall()).result()
    assert fields(held(caplog, "owner")) == (1, 0.0, 0.0, "SELECT", 1.0)


def test_nested_hold_counts_each_connections_calls(db, clock, tmp_path, caplog):
    other = database._make_connection(str(tmp_path / "other.db"))
    other.create_function("tick", -1, clock.tick)
    try:
        with database.write_transaction(None, scope="outer") as conn:
            conn.execute("SELECT 1")
            with database.write_transaction(other, scope="inner"):
                other.execute("SELECT tick()")
            conn.execute("SELECT 2")
    finally:
        database._release_connection(other)
    assert fields(held(caplog, "inner")) == (1, 1.0, 1.0, "SELECT", 0.0)
    assert fields(held(caplog, "outer")) == (2, 0.0, 0.0, "SELECT", 1.0)
