"""Real SQLite connections follow their worker lifetime, including thread churn."""

import asyncio
import contextlib
import functools
import logging
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from infra import database, db_async
from infra.db_connection import PooledConnection


@pytest.mark.parametrize("fail", [False, True])
def test_retired_threads_release_connections(isolated_db, fail):
    keeper = database.get_db()
    baseline = len(database._all_connections)
    opened = queue.Queue()

    def work():
        connection = database.get_db()
        opened.put(connection._conn)
        try:
            connection.execute("SELECT 1").fetchone()
            if fail:
                raise ValueError("worker failure")
        except ValueError:
            pass

    # Retain the Thread objects and raw handles: neither may retain a live
    # connection once the owning thread has finished. No forced GC or sweep.
    threads = [threading.Thread(target=work) for _ in range(24)]
    for thread in threads:
        thread.start()
        thread.join(timeout=5)
        assert not thread.is_alive()

    assert opened.qsize() == len(threads)
    assert len(database._all_connections) == baseline
    while not opened.empty():
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            opened.get_nowait().execute("SELECT 1")
    assert keeper.execute("SELECT 1").fetchone()[0] == 1


def test_active_pool_worker_reuses_connection_until_exit(isolated_db):
    baseline = len(database._all_connections)

    def borrow():
        connection = database.get_db()
        connection.execute("CREATE TABLE IF NOT EXISTS lifetime_probe (value TEXT)")
        connection.execute("INSERT INTO lifetime_probe VALUES ('uncommitted')")
        connection.close()
        assert not connection.in_transaction
        return connection._conn

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(borrow).result(timeout=5)
        second = pool.submit(borrow).result(timeout=5)
        assert first is second
        assert len(database._all_connections) == baseline + 1
        assert first.execute("SELECT count(*) FROM lifetime_probe").fetchone()[0] == 0

    assert len(database._all_connections) == baseline
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        first.execute("SELECT 1")


def test_explicit_close_releases_slot_and_allows_reopen(isolated_db):
    first = database.get_db()._conn
    database.close_thread_db()
    database.close_thread_db()
    assert first not in database._all_connections
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        first.execute("SELECT 1")
    second = database.get_db()._conn
    assert second is not first
    assert second.execute("SELECT 1").fetchone()[0] == 1


def test_failed_configuration_closes_partial_connection(isolated_db, monkeypatch):
    baseline = len(database._all_connections)
    real_connect = sqlite3.connect
    opened = []

    def connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.set_authorizer(lambda *_args: sqlite3.SQLITE_DENY)
        opened.append(connection)
        return connection

    monkeypatch.setattr(database.sqlite3, "connect", connect)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        database._make_connection(str(database.DB_PATH))
    assert len(opened) == 1
    assert len(database._all_connections) == baseline
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")


@pytest.mark.parametrize("first_closer", ["thread_exit", "shutdown"])
def test_a_busy_threads_connection_is_closed_once_by_that_thread(isolated_db, monkeypatch, first_closer):
    database.close_thread_db()
    ready, exit_worker = threading.Event(), threading.Event()
    closing, finish_close = threading.Event(), threading.Event()
    closers, opened = queue.Queue(), queue.Queue()
    real_connect = sqlite3.connect

    class Connection(PooledConnection):
        def close(self):
            closers.put(threading.get_ident())  # an ending thread's current_thread() is a stand-in
            closing.set()
            assert finish_close.wait(timeout=5)
            super().close()

    def connect(*args, **kwargs):
        return real_connect(*args, **({**kwargs, "factory": Connection} if "factory" in kwargs else kwargs))

    monkeypatch.setattr(database.sqlite3, "connect", connect)

    def work():
        db = database.get_db()  # held until this thread ends, as a caller's local is
        opened.put(db._conn)
        assert db.execute("SELECT 1").fetchone()[0] == 1
        ready.set()
        assert exit_worker.wait(timeout=5)

    worker = threading.Thread(target=work)
    shutdown = threading.Thread(target=database.shutdown_pool)
    worker.start()
    try:
        assert ready.wait(timeout=5)
        if first_closer == "thread_exit":
            exit_worker.set()
            assert closing.wait(timeout=5)
        shutdown.start()
        shutdown.join(timeout=5)
        assert not shutdown.is_alive()
        assert closing.is_set() == (first_closer == "thread_exit")
    finally:
        exit_worker.set()
        finish_close.set()
        worker.join(timeout=5)
        if shutdown.ident is not None:
            shutdown.join(timeout=5)

    assert not worker.is_alive()
    assert [closers.get_nowait() for _ in range(closers.qsize())] == [worker.ident]
    # The session's shared app may be running: its idle threads keep theirs until they next use the database.
    assert opened.get_nowait() not in database._all_connections


def test_pool_close_closes_its_own_threads_connections_and_leaves_shared_threads_theirs(isolated_db):
    """``run_off_db`` jobs share the default executor with other work, so theirs may be in use."""
    async def scenario():
        in_pool = await db_async.run_in_db(lambda: database.get_db()._conn)
        shared = await db_async.run_off_db(lambda: database.get_db()._conn)
        # Its own thread: to_thread could pick the shared one, which may close its own connection.
        closing_thread = threading.Thread(target=database.shutdown_pool)
        closing_thread.start()
        closing_thread.join(timeout=5)
        assert not closing_thread.is_alive()
        assert shared.retired and not shared.closed
        reopened = await db_async.run_in_db(lambda: database.get_db().execute("SELECT 3").fetchone()[0])
        return in_pool, shared, reopened

    in_pool, shared, reopened = asyncio.run(scenario())  # ends the default executor's threads
    assert reopened == 3
    assert in_pool.closed and in_pool not in database._all_connections
    assert shared.closed and shared not in database._all_connections


def test_pool_close_drops_a_connection_its_owner_closed_directly(isolated_db):
    """Nothing else would: only a thread's own pooled connection has a lifetime that releases it."""
    closed_directly = database._make_connection(str(database.DB_PATH))
    closed_directly.close()
    assert closed_directly in database._all_connections

    database.shutdown_pool()

    assert closed_directly not in database._all_connections


def test_pool_close_leaves_a_running_statement_to_its_thread(isolated_db, monkeypatch):
    """Nothing calls into a connection while another thread is inside a statement on it.

    SQLite would make that call wait for the statement, holding the GIL the statement
    needs, or crash without one. So the double refuses the call, where the real one would hang.
    """
    database.close_thread_db()
    inside, finish = threading.Event(), threading.Event()
    touched, out = [], {}
    real_connect = sqlite3.connect

    def untouched_by_others(name):
        def method(self, *args, **kwargs):
            if inside.is_set() and not finish.is_set() and threading.get_ident() != self.opened_by:
                touched.append(name)
                raise sqlite3.OperationalError(f"{name} from another thread during a statement")
            return getattr(PooledConnection, name)(self, *args, **kwargs)
        return method

    names = ("close", "commit", "rollback", "execute", "set_authorizer", "set_progress_handler")
    guarded = type("Guarded", (PooledConnection,), {name: untouched_by_others(name) for name in names})

    def connect(*args, **kwargs):
        conn = real_connect(*args, **({**kwargs, "factory": guarded} if "factory" in kwargs else kwargs))
        if isinstance(conn, guarded):
            conn.opened_by = threading.get_ident()
        return conn

    monkeypatch.setattr(database.sqlite3, "connect", connect)

    def block(value):
        inside.set()
        assert finish.wait(timeout=10)
        return value

    def work():
        db = database.get_db()
        db.create_function("block", 1, block)
        out["row"] = db.execute("SELECT block(7)").fetchone()[0]
        try:
            db.execute("SELECT 1")
        except sqlite3.ProgrammingError as error:
            out["next"] = str(error)
        out["reopened"] = database.get_db().execute("SELECT 2").fetchone()[0]

    worker = threading.Thread(target=work)
    shutdown = threading.Thread(target=database.shutdown_pool)
    worker.start()
    try:
        assert inside.wait(timeout=5)
        shutdown.start()
        shutdown.join(timeout=5)
        returned_first = not shutdown.is_alive() and worker.is_alive()
    finally:
        finish.set()
        worker.join(timeout=5)
        if shutdown.ident is not None:
            shutdown.join(timeout=5)

    assert touched == []
    assert returned_first, "the pool close waited for another thread's statement"
    assert out == {"row": 7, "next": "Cannot operate on a closed database.", "reopened": 2}


def test_pool_close_during_a_threads_write_keeps_all_of_it_or_none(isolated_db):
    path = str(database.DB_PATH)
    with database.write_transaction(None, scope="probe_schema") as db:
        db.execute("CREATE TABLE close_probe (part TEXT)")
    halfway = threading.Event()
    refused = []

    def work():
        with database.write_transaction(None, scope="whole_write") as db:
            db.executemany("INSERT INTO close_probe VALUES (?)", [("kept",), ("kept",)])
        try:
            with database.write_transaction(None, scope="half_write") as db:
                db.execute("INSERT INTO close_probe VALUES ('half')")
                halfway.set()
                deadline = time.monotonic() + 5
                while not getattr(db, "retired", False) and time.monotonic() < deadline:
                    time.sleep(0.01)
                db.execute("INSERT INTO close_probe VALUES ('half')")
        except sqlite3.ProgrammingError as error:
            refused.append(str(error))

    worker = threading.Thread(target=work)
    worker.start()
    assert halfway.wait(timeout=5)
    database.shutdown_pool()
    worker.join(timeout=10)

    assert not worker.is_alive()
    assert refused == ["Cannot operate on a closed database."]
    with contextlib.closing(sqlite3.connect(path, timeout=0)) as after:
        assert after.execute("SELECT part FROM close_probe").fetchall() == [("kept",), ("kept",)]
        after.execute("INSERT INTO close_probe VALUES ('next writer')")  # the refused write left no lock


@pytest.mark.parametrize("begin", ["BEGIN", "BEGIN IMMEDIATE"])
def test_pool_close_reports_a_checkpoint_another_thread_blocks(isolated_db, monkeypatch, caplog, begin):
    with database.write_transaction(None, scope="probe_schema") as db:
        db.execute("CREATE TABLE blocked_probe (value TEXT)")
    monkeypatch.setattr(sqlite3, "connect", functools.partial(sqlite3.connect, timeout=0))
    held, finish = threading.Event(), threading.Event()

    def work():
        cursor = database.get_db().cursor()
        cursor.execute(begin)
        cursor.execute("SELECT count(*) FROM blocked_probe").fetchone()
        held.set()
        finish.wait(timeout=10)
        cursor.execute("COMMIT")

    worker = threading.Thread(target=work)
    worker.start()
    try:
        assert held.wait(timeout=5)
        if begin == "BEGIN":  # frames the open read keeps in the log
            with database.write_transaction(None, scope="after_the_read") as db:
                db.execute("INSERT INTO blocked_probe VALUES ('kept')")
        with caplog.at_level(logging.INFO):
            database.shutdown_pool()
    finally:
        finish.set()
        worker.join(timeout=10)

    logged = [record.getMessage() for record in caplog.records]
    assert "wal_checkpoint on shutdown failed: another connection has a transaction open" in logged
    assert [line for line in logged if line.startswith("SQLite pool shut down")][0].endswith("WAL not fully checkpointed)")


def test_pool_close_with_no_connection_left_does_not_report_an_incomplete_checkpoint(isolated_db, monkeypatch, caplog):
    database.close_thread_db()
    monkeypatch.setattr(database, "_all_connections", [])
    with caplog.at_level(logging.INFO):
        database.shutdown_pool()

    logged = [record.getMessage() for record in caplog.records]
    assert [line for line in logged if "SQLite pool" in line or "checkpoint" in line] == [
        "SQLite pool shut down (0 connections, no checkpoint run)"
    ]


def test_pool_close_keeps_what_a_cursor_opened_earlier_commits(isolated_db):
    path = str(database.DB_PATH)
    with database.write_transaction(None, scope="probe_schema") as db:
        db.execute("CREATE TABLE cursor_probe (value TEXT)")
    opened, closed = threading.Event(), threading.Event()

    def work():
        db = database.get_db()
        cursor = db.cursor()
        opened.set()
        assert closed.wait(timeout=10)
        cursor.execute("INSERT INTO cursor_probe VALUES ('kept')")
        db.commit()

    worker = threading.Thread(target=work)
    worker.start()
    assert opened.wait(timeout=5)
    database.shutdown_pool()
    closed.set()
    worker.join(timeout=10)

    with contextlib.closing(sqlite3.connect(path)) as after:
        assert after.execute("SELECT value FROM cursor_probe").fetchall() == [("kept",)]


def test_interpreter_exit_closes_only_the_main_threads_connection(tmp_path):
    """A daemon thread still running at exit may be inside a statement, so nothing closes its connection."""
    script = """
import threading
from infra import database
from infra.db_connection import PooledConnection

close = PooledConnection.close
def reported(self):
    print("closed", self._owner_name, "by", threading.current_thread().name, flush=True)
    close(self)
PooledConnection.close = reported

opened = threading.Event()
def work():
    connection = database.get_db()
    opened.set()
    threading.Event().wait()

threading.Thread(target=work, name="daemon", daemon=True).start()
assert opened.wait(10)
database.get_db()
"""
    (tmp_path / "ws").mkdir()
    (tmp_path / "state").mkdir()
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=False,
        cwd=Path(database.__file__).parents[1],
        env={**os.environ, "CORSIA_WORKSPACE": str(tmp_path / "ws"), "CORSIA_STATE_DIR": str(tmp_path / "state")},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["closed MainThread by MainThread"]


def test_pool_close_ends_the_closing_threads_own_transaction(isolated_db):
    held = database.get_db()
    held.execute("CREATE TABLE IF NOT EXISTS own_probe (value TEXT)")
    held.commit()
    held.execute("INSERT INTO own_probe VALUES ('uncommitted')")
    assert held.in_transaction

    database.shutdown_pool()

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        held.execute("SELECT 1")
    with contextlib.closing(sqlite3.connect(str(database.DB_PATH), timeout=0)) as other:
        other.execute("INSERT INTO own_probe VALUES ('next writer')")
        other.commit()
        assert other.execute("SELECT value FROM own_probe").fetchall() == [("next writer",)]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork-only regression")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_forked_child_never_releases_parent_connections(isolated_db, monkeypatch):
    """A fork clears other threads' locals in the child; that must not close the parent's handles.

    uvloop's subprocess spawn runs PyOS_AfterFork_Child before exec. Releasing
    there closed parent SQLite handles in the child, which deadlocked on the
    WAL mutex while still holding the server's listen socket.
    """
    read_fd, write_fd = os.pipe()
    real_release = database._release_connection

    def recording_release(conn):
        os.write(write_fd, f"{os.getpid()}\n".encode())
        if os.getpid() == parent_pid:
            real_release(conn)

    monkeypatch.setattr(database, "_release_connection", recording_release)
    parent_pid = os.getpid()
    ready = threading.Event()
    exit_worker = threading.Event()

    def work():
        database.get_db().execute("SELECT 1").fetchone()
        ready.set()
        assert exit_worker.wait(timeout=5)

    worker = threading.Thread(target=work)
    worker.start()
    try:
        assert ready.wait(timeout=5)
        child = os.fork()
        if child == 0:
            os._exit(0)
        _, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        exit_worker.set()
        worker.join(timeout=5)
    os.close(write_fd)
    with os.fdopen(read_fd) as releases:
        assert releases.read().split() == [str(parent_pid)]


def _file_of(connection) -> str:
    return connection.execute("PRAGMA database_list").fetchone()["file"]


def test_worker_connection_follows_a_changed_database_path(isolated_db, monkeypatch, tmp_path):
    before = database.DB_PATH
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(lambda: database.get_db()._conn).result(timeout=5)
        assert _file_of(first) == str(before)
        monkeypatch.setattr(database, "DB_PATH", tmp_path / "next.db")
        second = pool.submit(lambda: database.get_db()._conn).result(timeout=5)
        assert second is not first
        assert _file_of(second) == str(tmp_path / "next.db")
        assert first not in database._all_connections
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            first.execute("SELECT 1")


def test_open_transaction_keeps_its_connection_across_a_path_change(isolated_db, monkeypatch, tmp_path):
    connection = database.get_db()
    connection.execute("CREATE TABLE IF NOT EXISTS path_probe (value TEXT)")
    connection.execute("INSERT INTO path_probe VALUES ('pending')")
    assert connection.in_transaction
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "next.db")
    assert database.get_db()._conn is connection._conn
    connection.commit()
    assert database.get_db()._conn is not connection._conn


def test_connection_is_recorded_under_the_path_it_opened(isolated_db, monkeypatch, tmp_path):
    """A path change while the connection opens cannot label it with the new path."""
    opened_on = database.DB_PATH
    real_make_connection = database._make_connection

    def open_then_switch(path):
        connection = real_make_connection(path)
        monkeypatch.setattr(database, "DB_PATH", tmp_path / "next.db")
        return connection

    monkeypatch.setattr(database, "_make_connection", open_then_switch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(lambda: database.get_db()._conn).result(timeout=5)
        assert _file_of(first) == str(opened_on)
        monkeypatch.setattr(database, "_make_connection", real_make_connection)
        second = pool.submit(lambda: database.get_db()._conn).result(timeout=5)
        assert _file_of(second) == str(tmp_path / "next.db")
