"""Rows are counted where they leave SQLite, in the job that read them."""

from __future__ import annotations

import pytest

from infra import database, db_async, db_connection, db_row_count, packed_rows, request_timing

READS = 20


@pytest.fixture
def row_store(isolated_db):
    with database.write_transaction(None, scope="seed_row_count") as db:
        db.execute("CREATE TABLE counted (id INTEGER PRIMARY KEY, name TEXT)")
        db.executemany(
            "INSERT INTO counted (name) VALUES (?)", [(f"row-{index}",) for index in range(READS)],
        )
    yield


def test_every_fetch_verb_counts_the_rows_it_hands_back(row_store):
    connection = database.get_db()

    with db_row_count.row_counter() as rows:
        assert len(connection.execute("SELECT id FROM counted ORDER BY id").fetchall()) == READS
        assert rows[0] == READS

        cursor = connection.cursor()
        cursor.execute("SELECT id FROM counted ORDER BY id LIMIT 3")
        assert cursor.fetchone() is not None
        assert rows[0] == READS + 1
        assert len(cursor.fetchmany(2)) == 2
        assert rows[0] == READS + 3
        assert cursor.fetchone() is None and cursor.fetchall() == []
        assert rows[0] == READS + 3

        assert sum(1 for _ in connection.execute("SELECT id FROM counted")) == READS
        assert rows[0] == 2 * READS + 3


def test_a_statement_that_hands_back_no_rows_counts_none(row_store):
    connection = database.get_db()

    with db_connection.job_cursors("row_count_no_rows") as rows:
        connection.execute("SELECT id FROM counted")  # prepared and stepped, never fetched
        connection.execute("PRAGMA user_version")  # a statement whose rows nobody takes
        assert rows[0] == 0

    with database.write_transaction(None, scope="row_count_write") as db:
        # The write path reads bookkeeping rows on its way in; the counter opens
        # after that, so what is measured here is the two statements themselves.
        with db_row_count.row_counter() as rows:
            db.execute("INSERT INTO counted (name) VALUES ('written')")
            db.executemany("INSERT INTO counted (name) VALUES (?)", [("again",), ("once more",)])
            assert rows[0] == 0


def test_the_job_frame_opens_the_counter_its_cursors_fill(row_store):
    connection = database.get_db()

    with db_connection.job_cursors("row_count_job") as rows:
        connection.execute("SELECT id FROM counted").fetchall()
        assert rows[0] == READS

    connection.execute("SELECT id FROM counted").fetchall()  # outside any job
    assert rows[0] == READS


def test_a_nested_read_counts_once_in_the_job_that_nested_it(row_store):
    with db_row_count.row_counter() as outer:
        with db_row_count.row_counter() as inner:
            db_row_count.add_rows(3)
            assert inner[0] == 3
        assert inner[0] == 3 and outer[0] == 3
        db_row_count.add_rows(1)
    assert outer[0] == 4

    db_row_count.add_rows(5)  # outside any frame: no counter, no error


def test_a_packed_read_counts_its_rows_once_on_a_pooled_cursor(row_store):
    connection = database.get_db()

    with db_connection.job_cursors("row_count_packed") as rows:
        assert len(packed_rows.fetch_all(connection, "SELECT id, name FROM counted")) == READS
        assert rows[0] == READS


def _read_counted_rows():
    return database.get_db().execute("SELECT id, name FROM counted").fetchall()


@pytest.mark.asyncio
async def test_rows_read_in_a_lane_job_reach_the_request(row_store):
    timing = request_timing.DbTiming()
    token = request_timing._request_db_timing.set(timing)
    try:
        # A job that opens this thread's pooled connection counts the setup rows it
        # reads in that same window, so exactness is measured on a warm connection.
        assert len(await db_async.run_in_db(_read_counted_rows)) == READS
        warmed = timing.rows_fetched
        assert warmed >= READS

        assert len(await db_async.run_in_db(_read_counted_rows)) == READS
        assert timing.rows_fetched - warmed == READS
        # The CPU is the job thread's own, so a job that ran Python spent some of it.
        assert timing.cpu_ns > 0
    finally:
        request_timing._request_db_timing.reset(token)


@pytest.mark.asyncio
async def test_a_failed_job_reports_the_rows_it_read_first(row_store):
    timing = request_timing.DbTiming()
    token = request_timing._request_db_timing.set(timing)
    try:
        def read_then_fail():
            database.get_db().execute("SELECT id FROM counted").fetchall()
            raise ValueError("job failure after reading")

        await db_async.run_in_db(_read_counted_rows)  # warm this thread's connection
        warmed = timing.rows_fetched
        with pytest.raises(ValueError, match="job failure"):
            await db_async.run_in_db(read_then_fail)
    finally:
        request_timing._request_db_timing.reset(token)

    assert timing.rows_fetched - warmed == READS
    assert timing.execution_ms > 0
