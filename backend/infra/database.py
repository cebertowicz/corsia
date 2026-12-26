from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from time import thread_time
from typing import Callable, Iterator

import infra.startup_progress as startup_progress
import infra.write_admission as write_admission  # mypy resolves a new submodule only this way
from infra import db_hold_spans, write_effects, write_lock_window
from infra.db_loop_guard import guard_write_off_event_loop
from infra.db_hold_callers import hold_callers
from infra.db_wal_checkpoint import WalCheckpoint, checkpoint_after_write
from infra.config import DB_PATH
from infra.db_connection import (
    _NoOpClose, PooledConnection, ThreadConnectionLifetime, apply_thread_lane, checkpoint_and_close,
    has_unfinished_statements, refuse_lane_write, register_message_sql_functions, report_unfinished_statements,
)

log = logging.getLogger(__name__)

_thread_local = threading.local()
_pool_lock = threading.Lock()
_all_connections: list[sqlite3.Connection] = []

CONNECTION_BUSY_TIMEOUT_MS = 5000
CONNECTION_BUSY_TIMEOUT_SECONDS = CONNECTION_BUSY_TIMEOUT_MS / 1000

# Temporary diagnosis, log only; must never grow into retries, recovery, or suppression.
# (1) Issue #1077: in-process writers queue FIFO on their file's ticket (infra.write_admission),
# so a lock refusal is a ticket wait past its bound or another process's writer, and the ticket
# names the holder; errorcode/errorname tell SQLITE_BUSY, SQLITE_BUSY_SNAPSHOT, SQLITE_LOCKED and
# CORSIA_ADMISSION_* (errorcode=None) apart. _log_database_lock, write_admission.sqlite_errorname_tag
# and write_admission._log_slow_wait, plus write_lock_window, are that fix's acceptance evidence: delete them in the change
# that settles it (24 h of production with zero in-process lock refusals), and no later than
# 2027-01-15.
# (2) Slow write holds stall every other writer on the file. The slow-hold warning names the
# holding callers (hold_callers), inclusive timings and process CPU, page-ins and block I/O (db_hold_spans).
# Spans: digest, status, commit, sql, turn-end effects, harvest, live_project, worker_end, rollup, deleg_facts, account_fs, dispatch, mut_wake, touched, account_holds, and an upgrade's backup_sync, backup_clone, backup_open, backup_fold, step_<from version> and validate; status can nest in digest.
# Delete them together once production logs show no hold over
# WRITE_TRANSACTION_SLOW_SECONDS for 7 consecutive days, and no later than 2027-01-15.
# Keeping either diagnostic past its date needs a reviewed change that says why and sets a new one: (2) moved from 2026-12-14 to 2027-01-15: write holds of 1 to 4.4 s with no CPU were still logged on Dec 20, 2026, and their cause is not yet named. (1) moved from 2026-12-14 to 2027-01-15: in-process admission refusals still occurred on Dec 25, 2026 (one 38 s hold refused four callers), so its settle condition is not met, and the per-minute window line is read together with the slow-hold warning.
WRITE_TRANSACTION_SLOW_SECONDS = 1.0


def _finish_write_hold(scope: str, started_at: float | None, admission: write_admission.Admission | None,
                       spans: dict[str, tuple[int, float]], started_thread: int | None,
                       started_cpu: float | None, started_usage: db_hold_spans.Usage | None = None) -> None:
    if started_at is None:  # BEGIN never succeeded, so nothing was held
        return
    held_for = time.monotonic() - started_at
    if admission is not None and admission.ticket is write_admission.MAIN_TICKET:
        write_lock_window.window.hold(scope, held_for, held_for < WRITE_TRANSACTION_SLOW_SECONDS)
    if held_for >= WRITE_TRANSACTION_SLOW_SECONDS:
        cpu = (f"held_cpu={thread_time() - started_cpu:.3f}s"
               if started_thread == threading.get_ident() and started_cpu is not None else "same_thread=0")
        log.warning("SQLite write transaction held: scope=%s held=%.3fs spans=%s callers=%s %s%s", scope, held_for,
                    db_hold_spans.format_spans(spans), hold_callers(), cpu, db_hold_spans.format_hold(started_usage, spans))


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


def _log_database_lock(scope: str, error: BaseException) -> None:
    """Distinguish unfinished statements from lock contention in diagnostics."""
    if not report_unfinished_statements(scope, error) and is_lock_refusal(error):
        log.error("SQLite database is locked: refused_scope=%s holders=%s errorcode=%s errorname=%s",
                  scope, write_admission.holders_summary(),
                  getattr(error, "sqlite_errorcode", None), getattr(error, "sqlite_errorname", None))


def _make_connection(path: str) -> sqlite3.Connection:
    """Open a new SQLite connection on ``path`` with standard settings."""
    conn = sqlite3.connect(path, check_same_thread=False, factory=PooledConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={CONNECTION_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL, faster than FULL
        setattr(conn, "wal_checkpoint", WalCheckpoint.configure(conn))
        conn.commit()
        apply_thread_lane(conn)
        register_message_sql_functions(conn)
        startup_progress.watch(conn)
    except BaseException:
        conn.close()
        raise
    with _pool_lock:
        _all_connections.append(conn)
    return conn


def get_db() -> sqlite3.Connection:
    """Return this thread's pooled connection, reopened if ``DB_PATH`` (read once) changed outside a transaction."""
    path = str(DB_PATH)
    conn = getattr(_thread_local, "conn", None)
    if conn is not None and getattr(_thread_local, "path", path) != path and not conn.in_transaction:
        close_thread_db()
        conn = None
    if conn is None:
        conn = _make_connection(path)
        _thread_local.conn, _thread_local.path = conn, path
        _thread_local.lifetime = ThreadConnectionLifetime(conn, _release_connection)
        log.debug("SQLite: new thread-local connection (thread %s)", threading.current_thread().name)
    return _NoOpClose(conn)


class TransactionOwnershipError(RuntimeError):
    """A frame claimed the outermost write boundary on an already-busy connection."""


class SchemaVersionError(RuntimeError):
    """The database cannot reach the current schema: any upgrade MigrationError, or empty at another version."""


def _rollback_thread_transaction() -> bool:
    """Rollback this thread's pooled transaction, if one is open."""
    connection = getattr(_thread_local, "conn", None)
    if connection is None or not connection.in_transaction:
        return False
    try:
        connection.rollback()
    except sqlite3.Error:
        close_thread_db()
        raise
    return True


@contextmanager
def db_job_boundary(scope: str) -> Iterator[None]:
    """Require one executor job to start and finish without owning a write."""
    if _rollback_thread_transaction():
        raise TransactionOwnershipError(
            f"{scope} inherited an open transaction from a prior DB job"
        )
    try:
        yield
    except BaseException:
        try:
            _rollback_thread_transaction()
        except sqlite3.Error:
            log.exception("failed to clear pooled transaction after %s", scope)
        raise
    if _rollback_thread_transaction():
        raise TransactionOwnershipError(
            f"{scope} returned with an uncommitted transaction; its writes were rolled back"
        )


def claim_connection(db: sqlite3.Connection | None, scope: str) -> tuple[sqlite3.Connection, bool]:
    """Resolve the connection a write frame works on and whether that frame owns it.

    ``db=None`` claims this thread's pooled connection as its owner, which needs a clean connection
    on a lane that may write; ``db=<connection>`` names the owner explicitly. One rule, shared by
    ``write_transaction`` and any caller that must fail once, before it starts a multi-step pass.
    """
    connection = db if db is not None else get_db()
    refuse_lane_write(connection, scope)
    owns_connection = db is None
    if owns_connection and connection.in_transaction:
        raise TransactionOwnershipError(
            f"{scope} claimed the outermost write transaction, but this thread's "
            "pooled connection is already inside one owned by another frame; "
            "pass that owner's connection as db= instead"
        )
    return connection, owns_connection


@contextmanager
def write_transaction(
    db: sqlite3.Connection | None, *, scope: str,
) -> Iterator[sqlite3.Connection]:
    """Run one write transaction whose ownership is declared, not guessed.

    ``get_db()`` shares a connection on each thread, so an open transaction
    does not identify its owner. The ``db`` argument declares ownership:

    * ``db=None`` claims the outermost boundary: this frame owns the connection
      and the transaction, so it requires a clean connection and is the only
      frame that may ``BEGIN``, ``commit``, ``rollback``, or ``close``.  A
      pooled connection already in a transaction has an unseen owner; nesting
      and closing would discard that owner's work, so this raises instead.
    * ``db=<connection>`` names the owner explicitly.  If that connection is
      already in a transaction, an enclosing frame on this call stack owns it:
      this frame nests with a ``SAVEPOINT`` and never commits, never rolls the
      outer transaction back, and never closes.  Because the owner is a caller
      that cannot commit while we are inside it, the savepoint is valid by
      construction rather than by convention.
    * ``db=<clean connection>`` delegates the transaction but not the
      connection: this frame begins and commits, and leaves the connection open
      for its owner.
    ``scope`` names the savepoint and is interpolated into SQL, so it must be
    a bare identifier; callers pass a literal.
    """
    if not scope.isidentifier():
        raise ValueError(f"transaction scope must be a bare identifier: {scope!r}")
    connection, owns_connection = claim_connection(db, scope)
    try:
        if connection.in_transaction:
            savepoint = f"{scope}_{uuid.uuid4().hex}"
            connection.execute(f"SAVEPOINT {savepoint}")
            effects_mark = write_effects.enter(connection)
            try:
                yield connection
            except BaseException:
                write_effects.leave(connection, effects_mark, ok=False)
                connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            write_effects.run(write_effects.leave(connection, effects_mark, ok=True))
            return
        started_at: float | None = None
        started_thread, started_cpu, started_usage = None, None, None
        admission: write_admission.Admission | None = None
        committed: list[write_effects.Effect] = []
        spans: dict[str, tuple[int, float]] | None = None
        try:
            guard_write_off_event_loop(scope)
            admission = write_admission.admit(connection, scope)
            connection.execute("BEGIN IMMEDIATE")
            spans = db_hold_spans.begin(connection)
            write_effects.begin(connection)
            started_thread, started_cpu, started_usage = threading.get_ident(), thread_time(), db_hold_spans.usage()
            started_at = time.monotonic()
            with startup_progress.database_io(connection):
                yield connection
                with db_hold_spans.span("commit"):
                    connection.commit()
            committed = write_effects.take(connection)
        except BaseException:
            write_effects.abort(connection)
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            if spans is not None:
                db_hold_spans.end()
            _finish_write_hold(scope, started_at, admission, {} if spans is None else spans, started_thread, started_cpu, started_usage)
            write_admission.release(admission)  # before effects, which may write
            if owns_connection:
                connection.close()
        try:
            write_effects.run(committed)
        finally:
            checkpoint_after_write(connection)
    except BaseException as error:
        _log_database_lock(scope, error)
        raise


def _release_connection(conn: sqlite3.Connection) -> None:
    """Claim physical close once, against thread exit, explicit close or shutdown."""
    with _pool_lock:
        if conn not in _all_connections:
            return
        _all_connections.remove(conn)
    try:
        conn.close()
    except sqlite3.Error as error:
        log.warning("thread-local conn close failed: %s", error)


def close_thread_db() -> None:
    """Explicitly close and remove the thread-local connection."""
    conn = getattr(_thread_local, "conn", None)
    if conn is not None:
        _release_connection(conn)
        _thread_local.conn = None
        _thread_local.lifetime = None


def shutdown_pool(reconfigure: Callable[[], None] | None = None) -> None:
    """Close the pool and optionally install its replacement under one admission boundary."""
    from infra.db_async import close_pool

    def close() -> None:
        global _thread_local
        with _pool_lock:
            conns = list(_all_connections)
            _all_connections.clear()
        checkpoint_and_close(conns)
        _thread_local = threading.local()
        if reconfigure is not None:
            reconfigure()
        log.info("SQLite pool shut down (%d connections closed, WAL checkpointed)", len(conns))

    close_pool(close)


def initialize_schema(conn: sqlite3.Connection) -> bool:
    """Create a fresh schema, or migrate an existing one forward to current.

    Returns True only when a fresh schema was created. An existing database at
    an older version is migrated in place rather than refused, so a schema
    change does not make the next deploy wait on a hand-run converter. A
    database this build cannot reach — no registered migration, or written by a
    newer build — is still refused rather than guessed at.
    """
    from infra.database_migrations import MigrationError, migrate_to_current
    from infra.schema import SCHEMA_SQL, SCHEMA_VERSION

    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    has_tables = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone() is not None
    if has_tables:
        if version != SCHEMA_VERSION:
            try:
                migrate_to_current(conn, SCHEMA_VERSION)
            except MigrationError as error:
                raise SchemaVersionError(str(error)) from error
        return False
    if version not in {0, SCHEMA_VERSION}:
        raise SchemaVersionError(
            f"empty database version {version} is not {SCHEMA_VERSION}; "
            "run the external database converter before startup"
        )
    try:
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_SQL)
        _init_fts(conn)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return True


def init_db() -> str:
    """Create or migrate the schema, then return each step's seconds for the start-up log (#3978)."""
    step = startup_progress.StepTimes()
    conn = get_db()
    step("upgrade", initialize_schema, conn)
    # Before serving, where the migrations ran: never inside a request.
    from core.node_usage_groups import ensure as ensure_node_usage_groups
    step("usage_groups", ensure_node_usage_groups, conn)
    step("close", conn.close)

    from connections import seed_builtin_connections
    step("connections", seed_builtin_connections)
    from events.observe_rules import sync_shipped_rules
    step("observe_rules", sync_shipped_rules, get_db())
    from events.connectors.github_screen.install import sync as sync_github_screen
    step("github_screen", sync_github_screen, get_db())

    from infra.subagent_caps import seed_subagent_caps
    step("subagent_caps", seed_subagent_caps)

    from infra.config import WORKSPACE
    from infra.corsia_agent_role_files import carry_workspace_conductor_role_files
    step("role_files", carry_workspace_conductor_role_files, WORKSPACE)
    step("progress", startup_progress.mark, "recovering")
    return str(step)


def _init_fts(conn: sqlite3.Connection) -> None:
    """Create FTS5 virtual tables and sync triggers."""
    from infra.db_fts import _init_fts as _fts
    _fts(conn)


def init_model_profiles():
    """Create model_profiles table if needed."""
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS model_profiles (
            model_id TEXT PRIMARY KEY,
            context_window INTEGER,
            temperature REAL,
            parallel_slots INTEGER DEFAULT 1,
            reasoning_budget INTEGER DEFAULT -1,
            flash_attention INTEGER DEFAULT 1,
            custom_args TEXT,
            max_tokens INTEGER,
            updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()
