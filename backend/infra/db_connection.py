"""Borrowed SQLite handles and their owning thread's resource lifetime."""

import logging
import os
import sqlite3
import sys
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager

from infra.db_hold_sql import SqlCalls, timed
from infra.db_row_count import CountingCursor, row_counter, stop_counting
from infra.db_wal_checkpoint import WalCheckpoint

log = logging.getLogger(__name__)

_jobs = threading.local()
# The executor lane a DB worker thread belongs to, set once when the thread
# starts. Kept apart from ``infra.database._thread_local``, which pool resets
# and test fixtures replace, so a lane thread's next connection is still opened
# for its lane.
_lane = threading.local()


def mark_thread_lane(lane: str) -> None:
    """Bind the current executor thread to a read-only lane (``read`` or ``bulk``)."""
    _lane.name = lane


def mark_pool_worker(lane: str | None = None) -> None:
    """Mark a DB pool's own thread, which runs nothing but admitted DB jobs, and bind it to its lane."""
    _lane.pool_worker = True
    if lane is not None:
        mark_thread_lane(lane)


def thread_lane() -> str | None:
    """The read-only lane this thread serves, or None for the default lane and every other thread."""
    return getattr(_lane, "name", None)


class LaneWriteError(RuntimeError):
    """A write transaction was opened on a read or bulk lane's read-only connection."""


# Statements a bulk-lane connection may run besides reading: a report prepares
# its data in TEMP tables, which ``query_only`` would refuse.
_BULK_READS = frozenset({
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
    sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_CREATE_TEMP_TABLE, sqlite3.SQLITE_CREATE_TEMP_INDEX, sqlite3.SQLITE_CREATE_TEMP_VIEW,
    sqlite3.SQLITE_CREATE_TEMP_TRIGGER, sqlite3.SQLITE_DROP_TEMP_TABLE, sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_VIEW, sqlite3.SQLITE_DROP_TEMP_TRIGGER,
})
_ROW_WRITES = frozenset({sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE})
# PRAGMAs that only report. Each may name a table or index; none may be assigned.
_READ_PRAGMAS = frozenset({
    "database_list", "table_list", "table_info", "table_xinfo", "index_list", "index_info",
    "index_xinfo", "foreign_key_list", "compile_options", "data_version", "page_count",
    "page_size", "freelist_count", "schema_version", "user_version",
})
_NAMED_PRAGMAS = frozenset({
    "table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list",
})


def _bulk_authorizer(action: int, arg1: str | None, arg2: str | None, db_name: str | None, _source) -> int:
    """Allow reads and TEMP writes; deny main writes, ATTACH/DETACH, other DDL and writing PRAGMAs."""
    if action in _BULK_READS:
        return sqlite3.SQLITE_OK
    if action in _ROW_WRITES:
        return sqlite3.SQLITE_OK if db_name == "temp" else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        name = (arg1 or "").lower()
        if name in _READ_PRAGMAS and (arg2 is None or name in _NAMED_PRAGMAS):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def register_message_sql_functions(conn: sqlite3.Connection) -> None:
    """Register the shared provider-limit classifier for transcript reads."""
    from subagents.provider_usage_limits import is_provider_usage_or_quota_limit

    conn.create_function("is_provider_usage_limit", 1, is_provider_usage_or_quota_limit, deterministic=True)


def apply_thread_lane(conn: "PooledConnection") -> None:
    """Make a new pooled connection read-only when its thread serves the read or bulk lane.

    The read lane sets ``query_only``. The bulk lane installs an authorizer
    instead, so a report can still build TEMP tables while any write to the main
    database fails at prepare. Neither stops ``BEGIN IMMEDIATE`` from taking the
    write lock on the bulk lane, so :func:`refuse_lane_write` guards that.
    """
    lane = thread_lane()
    if lane == "read":
        conn.execute("PRAGMA query_only=ON")
    elif lane == "bulk":
        conn.set_authorizer(_bulk_authorizer)
    conn.db_lane = lane


def refuse_lane_write(conn: sqlite3.Connection, scope: str) -> None:
    """Refuse a write transaction on a read or bulk lane's pooled connection."""
    lane = getattr(conn, "db_lane", None)
    if lane is not None:
        raise LaneWriteError(
            f"write transaction {scope} refused: the {lane} lane's connection is read-only; "
            "run this job with run_in_db"
        )


def retire_connections(conns: list[sqlite3.Connection]) -> list[sqlite3.Connection]:
    """Refuse new cursors on every connection, and return those the closing thread may release.

    With admission closed no DB job runs, so a DB pool thread's connection is idle. Any
    other thread may be inside a statement: closing its connection from here, or running
    anything on it, can crash free-threaded Python and deadlock a Python with a GIL. That
    thread closes its own, when it next asks for a connection or ends. Until then a cursor
    it already holds still works, and what it commits is kept.
    """
    pooled = [conn for conn in conns if isinstance(conn, PooledConnection)]
    for conn in pooled:
        conn.retired = True
    return [conn for conn in pooled if conn.pool_worker or conn.closed]


def checkpoint_wal(path: str) -> bool:
    """Fold the WAL back through a connection only this thread uses; whether all of it went."""
    if not os.path.exists(path):  # connecting would create it
        return False
    try:
        with closing(sqlite3.connect(path)) as conn:
            # Another connection's open transaction comes back as a row, not an exception.
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.Error as error:
        log.warning("wal_checkpoint on shutdown failed: %s", error)
        return False
    if busy:
        log.warning("wal_checkpoint on shutdown failed: another connection has a transaction open")
    return not busy


class PooledConnection(sqlite3.Connection):
    """A pool slot's connection whose cursors a running DB job can account for.

    A cursor whose statement is still stepping pins this connection's read
    snapshot. If it outlives its job, for example as a local of a frame held
    by the job's propagating exception, every later job on the pool thread
    reads stale rows and cannot begin a write (SQLITE_BUSY_SNAPSHOT).
    ``Connection.execute`` and its siblings do not call an overridden
    ``cursor()``, so they are routed through it here.
    """

    db_lane: str | None = None  # set by apply_thread_lane on a read or bulk lane
    wal_checkpoint: WalCheckpoint | None = None
    retired: bool = False  # set by retire_connections when the pool closes
    closed: bool = False
    sql_calls: SqlCalls | None = None  # set by db_hold_spans while this connection holds a write

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._owner_ident = threading.get_ident()
        self.pool_worker = getattr(_lane, "pool_worker", False)
        self._owner_name = threading.current_thread().name
        self._off_thread_producers: set[tuple] = set()
        self._off_thread_lock = threading.Lock()

    def close(self) -> None:
        super().close()
        self.closed = True

    def cursor(self, factory=CountingCursor):
        if self.retired:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if threading.get_ident() != self._owner_ident:
            producer = _producer(sys._getframe(1))
            with self._off_thread_lock:
                first = producer not in self._off_thread_producers
                self._off_thread_producers.add(producer)
            if first:
                log.error(
                    "pooled connection used off its owning thread: scope=%s owner=%s current=%s producer=%s",
                    getattr(_jobs, "scope", None), self._owner_name,
                    threading.current_thread().name, _describe(producer),
                )
        if self.sql_calls is not None and issubclass(factory, CountingCursor):
            factory = timed(factory)
        cursor = super().cursor(factory)
        cursors = getattr(_jobs, "cursors", None)
        if cursors is not None:
            cursors[cursor] = _producer(sys._getframe(1))
        return cursor

    def execute(self, sql, parameters=(), /):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters, /):
        return self.cursor().executemany(sql, parameters)

    def executescript(self, script, /):
        return self.cursor().executescript(script)


def _producer(frame) -> tuple:
    # A module that only forwards connection calls (a test wrapper) sets this flag so the
    # cursor is attributed to its caller, not to the forwarder.
    while frame is not None and (
        frame.f_code.co_filename == __file__ or frame.f_globals.get("__producer_transparent__")
    ):
        frame = frame.f_back
    return (frame.f_code, frame.f_lineno) if frame is not None else (None, 0)


def _describe(producer: tuple) -> str:
    code, line = producer
    if code is None:
        return "unknown"
    path = code.co_filename.replace(os.sep, "/")
    return f"{path.rpartition('/backend/')[2] or path}:{code.co_qualname}:{line}"


def job_cursor_producers() -> list[str]:
    """Name tracked producers without stepping or exposing their statements."""
    cursors = getattr(_jobs, "cursors", None)
    return sorted({_describe(producer) for producer in cursors.values()}) if cursors is not None else []


def has_unfinished_statements(error: BaseException) -> bool:
    """Whether SQLite refused this write because one of its own statements has not finished.

    The one answer to that question, shared by the report below and the lock
    classifier that follows: the refusal carries SQLITE_BUSY, but the
    unfinished statement belongs to the writer that hit it, so no other writer
    is holding anything.
    """
    return isinstance(error, sqlite3.OperationalError) and "sql statements in progress" in str(error).lower()


def is_lock_refusal(error: BaseException) -> bool:
    """Whether SQLite refused this write because another writer holds the lock.

    Classify on the type as well as the message: this codebase re-raises strings
    like "bridge error: OperationalError: database is locked" as ordinary errors,
    so text alone would report a downstream report of a lock as fresh contention.
    By code, only the BUSY family names another writer, and not all of it: a commit
    refused while one of the writer's own statements still runs carries BUSY too
    (#3725). LOCKED, a table lock within one connection or shared cache, is not one.
    """
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(error, sqlite3.OperationalError) and not has_unfinished_statements(error) and (
        "database is locked" in str(error).lower()
        or (isinstance(code, int) and code & 0xFF == sqlite3.SQLITE_BUSY)
    )


def report_unfinished_statements(scope: str, error: BaseException) -> bool:
    """Report a pending-statement commit refusal separately from a lock."""
    if not has_unfinished_statements(error):
        return False
    log.error("SQLite commit refused: statements still in progress: scope=%s producers=%s",
              scope, job_cursor_producers())
    return True


@contextmanager
def job_cursors(scope: str, rows: list[int] | None = None) -> Iterator[list[int]]:
    """Close every pooled cursor this job opened before the next job can run.

    The window also opens this job's row counter and yields it: every cursor
    created here adds the rows it hands back, so the caller can report how many
    rows the job read.

    Only cursors created on this thread's pooled connections while this job
    runs are owned; a nested job owns only its own. Private and caller-owned
    connections are never touched. A cursor escaping a job that returned is a
    contract violation: it is closed, so any later use raises, and logged. One
    held by a raised job's traceback is closed and, if its statement was still
    stepping, warned. Downgrade the raised-job WARNING to DEBUG, or delete
    it, once the producer named by this log is fixed, or after 14 days live
    with no WARNING. No SQL text or parameters are logged; they can carry
    private values.
    """
    outer = getattr(_jobs, "cursors", None)
    outer_scope = getattr(_jobs, "scope", None)
    owned: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
    _jobs.cursors, _jobs.scope = owned, scope
    try:
        with row_counter(rows) as counted:
            yield counted
    except BaseException as error:
        _jobs.cursors, _jobs.scope = outer, outer_scope
        _close(owned, scope, raised=type(error).__name__)
        raise
    _jobs.cursors, _jobs.scope = outer, outer_scope
    _close(owned, scope, raised=None)


def _close(owned: weakref.WeakKeyDictionary, scope: str, *, raised: str | None) -> None:
    for cursor, producer in list(owned.items()):
        step_error = None
        try:
            # sqlite3 steps one row ahead and releases a statement at its last
            # row, so a finished SELECT, an empty one and DML return None here
            # without stepping; only a statement still holding a pending row
            # (and its snapshot) yields one. The cursor closes next, so the
            # probed row is not lost to anyone. It is detached from the row
            # counter first: a row the caller never took is not a row it read.
            stop_counting(cursor)
            query = cursor.fetchone() is not None
        except sqlite3.ProgrammingError:
            continue  # its connection or cursor is already closed: no snapshot remains
        except sqlite3.Error as failure:
            # The statement was still stepping; name the failure it hit.
            query, step_error = True, type(failure).__name__
        cursor.close()
        if raised is None and query:
            log.error(
                "SQLite cursor outlived its DB job and was closed to release its read "
                "snapshot: scope=%s producer=%s query=%s step_error=%s",
                scope, _describe(producer), query, step_error,
            )
        elif query:
            log.warning(
                "SQLite query cursor held by a raised DB job was closed to release its read "
                "snapshot: scope=%s producer=%s error=%s step_error=%s",
                scope, _describe(producer), raised, step_error,
            )


class _NoOpClose:
    """Connection wrapper whose close() rolls back without closing the pool slot."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        object.__setattr__(self, "_conn", conn)

    def close(self) -> None:
        """Clear any pending transaction so WAL checkpoints aren't blocked.

        Pooled SQLite connections can retain implicit DML transactions after an
        exception. rollback() releases that state; after commit() it is a no-op.
        """
        try:
            object.__getattribute__(self, "_conn").rollback()
        except sqlite3.Error as e:
            log.debug("rollback during close failed: %s", e)

    def __getattr__(self, name: str):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name: str, value) -> None:
        if name == "_conn":
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_conn"), name, value)

    def __enter__(self):
        return object.__getattribute__(self, "_conn").__enter__()

    def __exit__(self, *args):
        return object.__getattribute__(self, "_conn").__exit__(*args)


class ThreadConnectionLifetime:
    """Release an exact pool slot when its thread-local lifetime ends.

    The pool tracks the raw connection, not this token. Clearing a thread's
    local dictionary therefore releases its slot even if raw handles or Thread
    objects are still referenced elsewhere. Explicit close and shutdown use the
    same owner callback, which claims each slot only once. It can run at any point in any
    thread, so it must never wait for a lock.

    Only the creating process may release. A fork clears the child's copies of
    other threads' locals before exec (uvloop spawns this way), and a child must
    never close the parent's SQLite handles: doing so can deadlock on a mutex a
    parent thread held at fork time, stranding the inherited listen socket.

    Interpreter exit runs finalizers on the main thread, so only the main thread's own
    slot is released there. A daemon thread may still be inside a statement on its own;
    SQLite recovers what it leaves at the next open.
    """

    def __init__(
        self, connection: sqlite3.Connection, release: Callable[[sqlite3.Connection], None],
    ) -> None:
        finalizer = weakref.finalize(self, _release_in_owner, os.getpid(), release, connection)
        # A settable property; the type stubs list no slot for it.
        finalizer.atexit = threading.current_thread() is threading.main_thread()  # type: ignore[misc]


def _release_in_owner(
    owner_pid: int, release: Callable[[sqlite3.Connection], None], connection: sqlite3.Connection,
) -> None:
    """Run release only in the process that opened the connection."""
    if os.getpid() == owner_pid:
        release(connection)
