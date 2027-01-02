"""Diagnostics for pooled SQLite connection ownership and unfinished statements."""

import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from infra import database, db_async
from infra.db_connection import job_cursors


def test_off_thread_connection_use_logs_once_per_producer(isolated_db, caplog):
    connection = database.get_db()
    caplog.set_level(logging.ERROR, logger="infra.db_connection")

    def use_connection():
        with job_cursors("foreign_job"):
            for _ in range(2):
                connection.execute("SELECT 1").fetchall()

    def use_again():
        with job_cursors("another_job"):
            connection.execute("SELECT 1").fetchall()

    with ThreadPoolExecutor(1, thread_name_prefix="foreign") as pool:
        pool.submit(use_connection).result()
        pool.submit(use_again).result()

    records = [r.getMessage() for r in caplog.records if "pooled connection used off its owning thread" in r.getMessage()]
    assert len(records) == 2
    assert "foreign_job" in records[0] and "use_connection" in records[0]
    assert "another_job" in records[1] and "use_again" in records[1]
    assert all("MainThread" in r and "foreign" in r for r in records)


def test_pool_shutdown_checkpoint_is_not_reported_as_off_thread_use(isolated_db, caplog):
    with ThreadPoolExecutor(1, thread_name_prefix="owner") as pool:
        pool.submit(lambda: database.get_db().execute("SELECT 1").fetchall()).result()
        caplog.set_level(logging.ERROR, logger="infra.db_connection")
        database.shutdown_pool()

    assert not any("pooled connection used off its owning thread" in r.getMessage() for r in caplog.records)


def test_pending_returning_commit_names_producer_without_lock_report(isolated_db, caplog):
    with database.write_transaction(None, scope="diagnostic_seed") as db:
        db.execute("CREATE TABLE diagnostic_rows (id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO diagnostic_rows VALUES (?)", [(1,), (2,)])
    caplog.set_level(logging.ERROR)

    def pending_write():
        with database.write_transaction(None, scope="diagnostic_write") as db:
            cursor = db.execute("UPDATE diagnostic_rows SET id=id RETURNING id")
            assert cursor.fetchone() is not None

    with pytest.raises(sqlite3.OperationalError, match="SQL statements in progress"):
        db_async._run_db_job(pending_write, "diagnostic_job")

    messages = [r.getMessage() for r in caplog.records]
    diagnostic = next(m for m in messages if "SQLite commit refused: statements still in progress" in m)
    assert "diagnostic_write" in diagnostic and "pending_write" in diagnostic
    assert "UPDATE" not in diagnostic and "diagnostic_rows" not in diagnostic
    assert not any("SQLite database is locked" in m for m in messages)
