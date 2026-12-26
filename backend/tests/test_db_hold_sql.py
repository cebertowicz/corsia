"""The slow-hold line splits a hold into time inside SQLite calls and time between them."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from infra import database
from infra.db_hold_sql import TimedCursor
from infra.db_row_count import CountingCursor

NAP = 0.03


def nap(value=0):
    time.sleep(NAP)
    return value


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sql.db")
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    database.close_thread_db()
    conn = database.get_db()
    conn.create_function("nap", -1, nap)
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
        conn.execute("INSERT INTO private_table VALUES (nap(?))", ("private-value",))
        conn.execute("SELECT 1")
    line = held(caplog, "slow")
    count, seconds, longest, keyword, gap = fields(line)
    assert (count, keyword) == (2, "INSERT")
    assert seconds >= longest >= NAP > gap
    assert "private" not in line


def test_sleep_between_statements_is_a_gap(db, caplog):
    with database.write_transaction(None, scope="gap") as conn:
        conn.execute("SELECT 1")
        time.sleep(NAP * 2)
        conn.execute("SELECT 2")
    count, seconds, _, _, gap = fields(held(caplog, "gap"))
    assert count == 2
    assert seconds < NAP * 2 <= gap


@pytest.mark.parametrize("fetch", [
    lambda cursor: [cursor.fetchone() for _ in range(3)],
    lambda cursor: cursor.fetchmany(3),
    lambda cursor: cursor.fetchall(),
    list,
], ids=["fetchone", "fetchmany", "fetchall", "iteration"])
def test_fetch_time_counts(db, caplog, fetch):
    db.executemany("INSERT INTO private_table VALUES (?)", [(1,), (2,), (3,)])
    db.commit()
    with database.write_transaction(None, scope="fetch") as conn:
        # execute steps the first row only, so the two slow rows are stepped by the fetch
        cursor = conn.execute("SELECT CASE WHEN x > 1 THEN nap(x) ELSE x END FROM private_table ORDER BY rowid")
        assert [row[0] for row in fetch(cursor)] == [1, 2, 3]
    _, seconds, longest, keyword, gap = fields(held(caplog, "fetch"))
    assert keyword == "SELECT"
    assert seconds >= NAP * 2 and longest >= NAP > gap


def test_commit_stays_out_of_sql_and_the_gap(db, caplog, monkeypatch):
    commit = database.PooledConnection.commit

    def slow_commit(self):
        nap()
        commit(self)

    monkeypatch.setattr(database.PooledConnection, "commit", slow_commit)
    with database.write_transaction(None, scope="slow_commit") as conn:
        conn.execute("SELECT 1")
    line = held(caplog, "slow_commit")
    count, seconds, _, _, gap = fields(line)
    assert count == 1
    assert seconds < NAP and gap < NAP
    assert float(re.search(r"commit:1/([\d.]+)s", line)[1]) >= NAP


def test_rolled_back_hold_runs_the_last_gap_to_its_end(db, caplog):
    with pytest.raises(ValueError):
        with database.write_transaction(None, scope="rolled_back"):
            time.sleep(NAP)
            raise ValueError("rollback")
    line = held(caplog, "rolled_back")
    assert " spans=- " in line and "sql_max" not in line
    assert float(re.search(r" gap_max=([\d.]+)s$", line)[1]) >= NAP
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
        before.execute("SELECT nap()").fetchall()
    assert reads_as_usual(db.execute("SELECT 1"))
    assert db.sql_calls is None
    assert inside.fetchall()[0][0] == 1
    count, _, _, _, gap = fields(held(caplog, "cursors"))
    assert count == 1 and gap >= NAP


def test_another_thread_on_the_holding_connection_is_not_counted(db, caplog):
    with database.write_transaction(None, scope="owner") as conn:
        conn.execute("SELECT 1")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(lambda: conn.execute("SELECT nap()").fetchall()).result()
    count, seconds, _, _, gap = fields(held(caplog, "owner"))
    assert count == 1 and seconds < NAP <= gap


def test_nested_hold_counts_each_connections_calls(db, tmp_path, caplog):
    other = database._make_connection(str(tmp_path / "other.db"))
    other.create_function("nap", -1, nap)
    try:
        with database.write_transaction(None, scope="outer") as conn:
            conn.execute("SELECT 1")
            with database.write_transaction(other, scope="inner"):
                other.execute("SELECT nap()")
            conn.execute("SELECT 2")
    finally:
        database._release_connection(other)
    assert fields(held(caplog, "inner"))[0] == 1
    count, seconds, _, _, gap = fields(held(caplog, "outer"))
    assert count == 2 and seconds < NAP <= gap
