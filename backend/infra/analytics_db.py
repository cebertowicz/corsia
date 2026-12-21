"""DuckDB-backed analytical store for CORSIA product events.

The analytics DB is separate from the OLTP SQLite DB so percentile/group-by
workloads cannot block the request path. The schema bootstraps idempotently on
first open and uses one process-wide DuckDB connection.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Callable, Iterator, ParamSpec, TypeVar

from infra import startup_progress
from infra.config import ANALYTICS_DB_PATH

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)

_conn: "duckdb.DuckDBPyConnection | None" = None
_connection_lock = threading.RLock()
_P = ParamSpec("_P")
_R = TypeVar("_R")


def serialized(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Serialize a complete operation on the shared connection, including fetches."""
    @wraps(fn)
    def locked(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _connection_lock:
            return fn(*args, **kwargs)
    return locked

# Kept apart so the thread-name conversion can rebuild them one statement at a time.
_PRODUCT_EVENT_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_pe_cat_act_ts ON product_events (category, action, ts)",
    "CREATE INDEX IF NOT EXISTS idx_pe_proj_ts ON product_events (project_id, ts)",
)

_BOOTSTRAP_DDL = """
CREATE TABLE IF NOT EXISTS product_events (
    ts TIMESTAMP NOT NULL,
    category VARCHAR NOT NULL,
    action VARCHAR NOT NULL,
    properties JSON,
    thread_id VARCHAR,
    project_id VARCHAR
);
""" + "".join(f"{statement};\n" for statement in _PRODUCT_EVENT_INDEXES) + """CREATE TABLE IF NOT EXISTS request_timing_daily (
    day DATE NOT NULL,
    method VARCHAR NOT NULL,
    route VARCHAR NOT NULL,
    status_class VARCHAR NOT NULL,
    count BIGINT NOT NULL,
    sum_ms DOUBLE NOT NULL,
    max_ms DOUBLE NOT NULL,
    sum_bytes BIGINT,
    max_bytes BIGINT,
    buckets INTEGER[] NOT NULL,
    PRIMARY KEY (day, method, route, status_class)
);
CREATE TABLE IF NOT EXISTS request_slow (
    ts TIMESTAMP NOT NULL,
    method VARCHAR NOT NULL,
    route VARCHAR NOT NULL,
    status INTEGER NOT NULL,
    dur_ms DOUBLE NOT NULL,
    dbq_ms DOUBLE NOT NULL,
    db_ms DOUBLE NOT NULL,
    response_bytes BIGINT
);
-- Response bytes are nullable with no default: rows written before byte measurement
-- began are unknown, never zero.
ALTER TABLE request_timing_daily ADD COLUMN IF NOT EXISTS sum_bytes BIGINT;
ALTER TABLE request_timing_daily ADD COLUMN IF NOT EXISTS max_bytes BIGINT;
ALTER TABLE request_slow ADD COLUMN IF NOT EXISTS response_bytes BIGINT;
-- Per-lane DB wait and work. Nullable with no default: a row written before the
-- lanes existed did not measure them, so it reads as unknown, never as zero.
ALTER TABLE request_slow ADD COLUMN IF NOT EXISTS dbq_read_ms DOUBLE;
ALTER TABLE request_slow ADD COLUMN IF NOT EXISTS db_read_ms DOUBLE;
ALTER TABLE request_slow ADD COLUMN IF NOT EXISTS dbq_bulk_ms DOUBLE;
ALTER TABLE request_slow ADD COLUMN IF NOT EXISTS db_bulk_ms DOUBLE;
CREATE TABLE IF NOT EXISTS worker_wait_daily (
    day DATE NOT NULL,
    outcome VARCHAR NOT NULL,
    count BIGINT NOT NULL,
    sum_ms DOUBLE NOT NULL,
    max_ms DOUBLE NOT NULL,
    buckets INTEGER[] NOT NULL,
    PRIMARY KEY (day, outcome)
);
-- Browser-side request timing (see infra/client_request_timing.py): one row per day, engine, method,
-- route template and measure. A request whose browser left a measure unfilled adds no row for it.
CREATE TABLE IF NOT EXISTS client_request_timing_daily (
    day DATE NOT NULL,
    engine VARCHAR NOT NULL,
    method VARCHAR NOT NULL,
    route VARCHAR NOT NULL,
    measure VARCHAR NOT NULL,
    count BIGINT NOT NULL,
    sum_ms DOUBLE NOT NULL,
    max_ms DOUBLE NOT NULL,
    buckets INTEGER[] NOT NULL,
    PRIMARY KEY (day, engine, method, route, measure)
);
-- request_slow has no index. Nothing in the app reads it, the nightly age prune is
-- a range delete that row-group min/max already narrows, and deleting through
-- the old ts index failed ('Failed to delete all rows from index'), invalidating
-- the shared connection so every later flush failed until restart.
DROP INDEX IF EXISTS idx_request_slow_ts;
"""

# Stores written before the thread rename hold the column as ``session_id``. Both indexes
# depend on the table, so a plain ``RENAME COLUMN`` fails with "Dependency Error: Cannot
# alter entry ... because there are entries that depend on it".
#
# Each statement autocommits; there is no explicit transaction. Dropping an index and
# recreating it under the same name inside ONE transaction aborts the process on duckdb
# 1.5.3 and 1.5.4 ("libc++abi: Pure virtual function called!") on any store that already
# exists on disk, which is the only case this runs on. Do not wrap these in a
# transaction; a test converts the store in a child process so such an abort fails a test
# instead of ending the run.
#
# After the rename, both indexes are created again, one statement each. A failure at any
# point leaves a store that still takes the positional insert of either build, and the
# next open heals it: the bootstrap DDL recreates any missing index before this step, and
# the guard retries a rename that did not happen.
#
# Startup runs this (app_startup_init), and its launchers fail a start that shows no
# progress for a minute. DuckDB work makes no startup heartbeat, so the step beats after
# each statement and each batch. Outside startup a beat does nothing.
_RENAME_SQL = (
    "DROP INDEX IF EXISTS idx_pe_cat_act_ts",
    "DROP INDEX IF EXISTS idx_pe_proj_ts",
    "ALTER TABLE product_events RENAME COLUMN session_id TO thread_id",
)

# Values an older build writes after a rollback are converted at the next open, so these
# run outside the column guard and stay idempotent through their WHERE clauses. Each pair
# is a probe, so an open with nothing to convert skips the update, and the update itself,
# run over one batch of rowids at a time so no single statement grows with the store.
_PE_CATEGORY_WHERE = "category = 'session'"
# The reason lives in the properties JSON; merging one key keeps every other key.
_PE_REASON_WHERE = (
    "category = 'context' AND action = 'boundary_changed' "
    "AND json_extract_string(properties, '$.reason') = 'session_context_changed'"
)
_VALUE_REWRITES = (
    (
        "SELECT 1 FROM product_events WHERE " + _PE_CATEGORY_WHERE + " LIMIT 1",
        "UPDATE product_events SET category = 'thread' WHERE " + _PE_CATEGORY_WHERE
        + " AND rowid >= ? AND rowid < ?",
    ),
    (
        "SELECT 1 FROM product_events WHERE " + _PE_REASON_WHERE + " LIMIT 1",
        "UPDATE product_events SET properties = json_merge_patch(properties, "
        "'{\"reason\": \"thread_context_changed\"}') WHERE " + _PE_REASON_WHERE
        + " AND rowid >= ? AND rowid < ?",
    ),
)
# About one second per batch on a 10M-row store (duckdb 1.5.3).
_REWRITE_BATCH_ROWS = 1_000_000


def _product_event_columns(conn: "duckdb.DuckDBPyConnection") -> set[str]:
    """Return the column names of ``product_events``."""
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'product_events'"
    ).fetchall()
    return {row[0] for row in rows}


def _convert_thread_names(conn: "duckdb.DuckDBPyConnection") -> None:
    """Convert a store written before the thread rename; never raise.

    Raising here would leave ``get_db()`` without a connection, so every later emit would
    fail until restart. A failure is logged and the store is handed back as it is; the
    next open finishes the conversion.
    """
    try:
        columns = _product_event_columns(conn)
        if "session_id" in columns and "thread_id" not in columns:
            for statement in (*_RENAME_SQL, *_PRODUCT_EVENT_INDEXES):
                conn.execute(statement)
                startup_progress.beat()
        _rewrite_values(conn)
    except Exception as exc:  # noqa: BLE001  # analytics is non-load-bearing
        log.warning("analytics thread-name conversion failed; the next open retries: %s", exc)


def _rewrite_values(conn: "duckdb.DuckDBPyConnection") -> None:
    """Rewrite old values in rowid batches, beating after each; skip when none are left."""
    for probe, update in _VALUE_REWRITES:
        if conn.execute(probe).fetchone() is None:
            continue
        last = conn.execute("SELECT max(rowid) FROM product_events").fetchone()[0]
        for start in range(0, last + 1, _REWRITE_BATCH_ROWS):
            conn.execute(update, [start, start + _REWRITE_BATCH_ROWS])
            startup_progress.beat()


@serialized
def get_db() -> "duckdb.DuckDBPyConnection":
    """Return the singleton; callers must hold the connection lock through use and fetch.

    Prefer ``connection()`` for production operations. This function only protects
    opening and publication; its returned connection is not locked after return.
    """
    global _conn
    if _conn is not None:
        return _conn
    import duckdb

    ANALYTICS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    log.info("opening analytics DB at %s", ANALYTICS_DB_PATH)
    conn = duckdb.connect(str(ANALYTICS_DB_PATH))
    conn.execute(_BOOTSTRAP_DDL)
    _convert_thread_names(conn)
    _conn = conn
    return _conn


@contextmanager
def connection() -> Iterator["duckdb.DuckDBPyConnection"]:
    """Hold the connection lock through the caller's complete operation."""
    with _connection_lock:
        yield get_db()


@contextmanager
def cursor_connection() -> Iterator["duckdb.DuckDBPyConnection"]:
    """Clear failed cursor operations' retained frames while the connection is locked.

    Callers close and delete their cursor inside the context before an error leaves.
    """
    failure = None
    with connection() as db:
        try:
            yield db
        except Exception as exc:
            log.exception("analytics cursor operation failed")
            from infra.exception_cleanup import clear_exception_frames

            clear_exception_frames(exc)
            failure = exc
    if failure is not None:
        raise failure


@serialized
def close() -> None:
    """Close the singleton connection if it is open."""
    global _conn
    if _conn is None:
        return
    try:
        _conn.close()
    except Exception as exc:  # noqa: BLE001  # silent-swallow: shutdown path
        log.warning("error closing analytics db: %s", exc)
    finally:
        _conn = None


def _reset_for_tests() -> None:
    """Drop the singleton so tests can open a different path."""
    close()
