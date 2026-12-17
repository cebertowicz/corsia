"""Rows are counted where they leave SQLite, in the job that read them."""

from __future__ import annotations

import threading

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


def test_iterating_a_cursor_counts_its_rows_and_stays_its_own_iterator(row_store):
    """``for row in cursor`` counts rows, and ``iter(cursor) is cursor`` still holds.

    SQLite's cursor is its own iterator and hands over one row at a time. The
    counting subclass has to keep both halves of that: an override that made the
    cursor a generator over chunks would report a different cursor from the one the
    caller opened, and would step past the rows the caller asked for.
    """
    assert iter(database.get_db().cursor()) is not None  # a cursor, not a generator

    with db_row_count.row_counter() as rows:
        cursor = database.get_db().cursor()  # inside the frame: that is when it binds the counter
        assert iter(cursor) is cursor
        cursor.execute("SELECT id FROM counted ORDER BY id")
        assert sum(1 for _ in cursor) == READS
        assert rows[0] == READS


def test_a_loop_that_stops_early_counts_and_loses_only_the_rows_it_took(row_store):
    """Breaking after one row counts one, and the row after it is still there.

    The chunked iteration this replaced stepped 256 rows at a time, so an early
    break billed the request for up to 255 rows it never took, and the caller lost
    them too: ``fetchone`` afterwards returned the *third* row of the read, because
    the second had been consumed inside the chunk and handed to nobody.
    """
    wanted = [row[0] for row in database.get_db().execute(
        "SELECT id FROM counted ORDER BY id LIMIT 3").fetchall()]

    with db_row_count.row_counter() as rows:
        cursor = database.get_db().cursor()  # inside the frame: that is when it binds the counter
        cursor.execute("SELECT id FROM counted ORDER BY id LIMIT 3")
        taken = None
        for row in cursor:
            taken = row[0]
            break
        assert rows[0] == 1

        second = cursor.fetchone()
        assert rows[0] == 2

    assert taken == wanted[0]
    assert second is not None and second[0] == wanted[1]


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
        # Exact on every job: the two may land on different pool threads, and the one
        # that opens its pooled connection reports only its own read (see
        # test_opening_a_pooled_connection_adds_nothing_to_the_read_it_serves).
        assert len(await db_async.run_in_db(_read_counted_rows)) == READS
        assert timing.rows_fetched == READS

        assert len(await db_async.run_in_db(_read_counted_rows)) == READS
        assert timing.rows_fetched == 2 * READS
        # The CPU is the job thread's own, so a job that ran Python spent some of it.
        assert timing.cpu_ns > 0
    finally:
        request_timing._request_db_timing.reset(token)


def test_opening_a_pooled_connection_adds_nothing_to_the_read_it_serves(row_store):
    """A job that opens its own pooled connection reports its own rows, not its own plus two.

    A brand-new thread has no pooled connection, so this is the case a full test run
    hits and a single-file run never does: the job's window contains the connection
    opening, and that opening reads two rows for itself (`PRAGMA page_size` and
    `PRAGMA database_list`, both inside WalCheckpoint.configure). They belong to no
    read, so the figure stays the caller's.
    """
    seen: list[tuple[int, int]] = []

    def worker():
        with db_connection.job_cursors("row_count_fresh_connection") as rows:
            opened = rows[0]
            database.get_db().execute("SELECT id, name FROM counted").fetchall()
            seen.append((opened, rows[0] - opened))

    thread = threading.Thread(target=worker, name="fresh-connection-job")
    thread.start()
    thread.join()

    assert seen == [(0, READS)]


def test_the_row_only_the_close_probe_takes_is_not_counted(row_store):
    """The row ``job_cursors`` fetches to check a leftover cursor is nobody's read.

    A job that leaves a statement mid-flight is closed for it: the frame fetches one
    row through that same cursor to learn whether it still pins a read snapshot, and
    the row it fetches is one nobody was handed. The cursor holds the job's counter,
    so the probe has to be detached from it first. The total is read after the frame
    closes: the probe runs after the frame's own window ends, so a figure taken
    inside it cannot see the row, which is how this went unnoticed once.
    """
    totals: list[tuple[int, int]] = []

    def worker():
        connection = database.get_db()
        with db_connection.job_cursors("row_count_close_probe") as rows:
            cursor = connection.cursor()
            cursor.execute("SELECT id, name FROM counted ORDER BY id")  # left unfetched
            inside = rows[0]
        totals.append((inside, rows[0]))

    thread = threading.Thread(target=worker, name="close-probe-job")
    thread.start()
    thread.join()

    assert totals == [(0, 0)]


@pytest.mark.asyncio
async def test_a_failed_job_reports_the_rows_it_read_first(row_store):
    timing = request_timing.DbTiming()
    token = request_timing._request_db_timing.set(timing)
    try:
        def read_then_fail():
            database.get_db().execute("SELECT id FROM counted").fetchall()
            raise ValueError("job failure after reading")

        await db_async.run_in_db(_read_counted_rows)  # a first job, so this is not the only window
        warmed = timing.rows_fetched
        with pytest.raises(ValueError, match="job failure"):
            await db_async.run_in_db(read_then_fail)
    finally:
        request_timing._request_db_timing.reset(token)

    assert timing.rows_fetched - warmed == READS
    assert timing.execution_ms > 0
