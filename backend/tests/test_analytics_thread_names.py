"""The analytics store names threads thread, and converts a store written before that.

Each case opens its own disposable DuckDB file and resets the module singleton around
it, so no case reads or writes ``ANALYTICS_DB_PATH`` from config.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND_DIR)

from infra import analytics, analytics_db, config  # noqa: E402

# The conversion runs in a child process: an abort there ends the child, not this run.
_CONVERT_IN_A_CHILD = """
import sys
from pathlib import Path

from infra import analytics_db

analytics_db.ANALYTICS_DB_PATH = Path(sys.argv[1])
analytics_db.get_db()
"""

# Startup's own open, in a child for the same reason. A logged failure fails the case.
_OPEN_AT_STARTUP_IN_A_CHILD = """
import sys
from pathlib import Path

from infra import analytics_db

analytics_db.ANALYTICS_DB_PATH = Path(sys.argv[1])

import app_startup_init


class FailingLogger:
    def exception(self, message):
        raise SystemExit(message)


app_startup_init._open_analytics_store(FailingLogger())
"""

# The layout a store had before the rename. Both indexes depend on the table, so a
# plain RENAME COLUMN fails on it (reproduced on duckdb 1.5.3).
_PRE_RENAME_DDL = """
CREATE TABLE product_events (
    ts TIMESTAMP NOT NULL,
    category VARCHAR NOT NULL,
    action VARCHAR NOT NULL,
    properties JSON,
    session_id VARCHAR,
    project_id VARCHAR
);
CREATE INDEX idx_pe_cat_act_ts ON product_events (category, action, ts);
CREATE INDEX idx_pe_proj_ts ON product_events (project_id, ts);
"""

_INDEXES = ["idx_pe_cat_act_ts", "idx_pe_proj_ts"]

# An older build writes the boundary reason inside the properties JSON, beside other keys.
_BOUNDARY_PROPERTIES = {"reason": "session_context_changed", "native_cancelled": True}


@pytest.fixture
def store(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "analytics.duckdb"
    monkeypatch.setattr(config, "ANALYTICS_DB_PATH", db_path)
    monkeypatch.setattr(analytics_db, "ANALYTICS_DB_PATH", db_path)
    analytics_db._reset_for_tests()
    yield db_path
    analytics_db._reset_for_tests()


def _seed_pre_rename_store(db_path: Path) -> None:
    """Write a pre-rename store holding a boundary row and a thread-lifecycle row."""
    import duckdb

    conn = duckdb.connect(str(db_path))
    conn.execute(_PRE_RENAME_DDL)
    conn.execute(
        "INSERT INTO product_events VALUES (?, 'context', 'boundary_changed', ?, 'thr-1', 'corsia')",
        [datetime.now(timezone.utc), json.dumps(_BOUNDARY_PROPERTIES)],
    )
    conn.execute(
        "INSERT INTO product_events VALUES (?, 'session', 'started', '{}', 'thr-2', 'corsia')",
        [datetime.now(timezone.utc)],
    )
    conn.close()


def _columns(conn) -> list[tuple[int, str]]:
    return conn.execute(
        "SELECT ordinal_position, column_name FROM information_schema.columns "
        "WHERE table_name = 'product_events' ORDER BY ordinal_position"
    ).fetchall()


def _indexes(conn) -> list[str]:
    return sorted(
        row[0]
        for row in conn.execute(
            "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'product_events'"
        ).fetchall()
    )


def _convert_in_a_fresh_process(
    db_path: Path, script: str = _CONVERT_IN_A_CHILD,
) -> subprocess.CompletedProcess[str]:
    """Open the store from a new process, the way an upgrade does."""
    root = db_path.parent
    env = {
        **os.environ,
        "CORSIA_ANALYTICS_DISABLE": "0",
        "PYTHONPATH": _BACKEND_DIR,
        "CORSIA_WORKSPACE": str(root / "workspace"),
        "CORSIA_STATE_DIR": str(root / "state"),
    }
    Path(env["CORSIA_WORKSPACE"]).mkdir(parents=True, exist_ok=True)
    Path(env["CORSIA_STATE_DIR"]).mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-c", script, str(db_path)],
        env=env, capture_output=True, text=True,
    )


def test_pre_rename_store_starts_on_the_old_layout(store) -> None:
    """Case 1: the store this conversion exists for, before the step runs."""
    import duckdb

    _seed_pre_rename_store(store)
    conn = duckdb.connect(str(store))
    try:
        assert _columns(conn)[4] == (5, "session_id")
        assert "thread_id" not in {name for _, name in _columns(conn)}
        assert _indexes(conn) == _INDEXES
    finally:
        conn.close()


def test_open_converts_the_column_the_category_and_the_reason(store) -> None:
    """Case 2: one open of an existing store moves it to the thread names."""
    _seed_pre_rename_store(store)
    converted = _convert_in_a_fresh_process(store)
    assert converted.returncode == 0, converted.stderr

    conn = analytics_db.get_db()

    assert _columns(conn)[4] == (5, "thread_id")
    assert conn.execute(
        "SELECT category FROM product_events WHERE action = 'started'"
    ).fetchall() == [("thread",)]

    properties = json.loads(conn.execute(
        "SELECT properties FROM product_events WHERE action = 'boundary_changed'"
    ).fetchone()[0])
    assert properties["reason"] == "thread_context_changed"
    # Every other key survives the merge.
    assert properties["native_cancelled"] is True
    assert _indexes(conn) == _INDEXES


def test_startup_converts_the_store_before_any_request(store) -> None:
    """Startup opens the store off the loop, so no request waits on the conversion."""
    _seed_pre_rename_store(store)
    converted = _convert_in_a_fresh_process(store, _OPEN_AT_STARTUP_IN_A_CHILD)
    assert converted.returncode == 0, converted.stderr

    # Read the store raw: get_db() would convert it itself and hide a startup that did not.
    import duckdb

    conn = duckdb.connect(str(store))
    try:
        assert _columns(conn)[4] == (5, "thread_id")
        assert conn.execute(
            "SELECT category FROM product_events WHERE action = 'started'"
        ).fetchall() == [("thread",)]
        assert _indexes(conn) == _INDEXES
    finally:
        conn.close()


def test_startup_leaves_a_disabled_store_unopened(store, monkeypatch) -> None:
    """With analytics disabled, startup creates no store and opens no connection."""
    import app_startup_init

    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "1")
    app_startup_init._open_analytics_store(logging.getLogger(__name__))

    assert not store.exists()
    assert analytics_db._conn is None


def test_a_second_open_changes_nothing(store) -> None:
    """Case 3: the step is idempotent across opens."""
    _seed_pre_rename_store(store)
    query = "SELECT category, action, properties, thread_id FROM product_events ORDER BY action"

    assert _convert_in_a_fresh_process(store).returncode == 0
    analytics_db._reset_for_tests()
    first = analytics_db.get_db().execute(query).fetchall()

    # Close before the next process opens the same file.
    analytics_db._reset_for_tests()
    assert _convert_in_a_fresh_process(store).returncode == 0

    second = analytics_db.get_db()
    assert second.execute(query).fetchall() == first
    assert _columns(second)[4] == (5, "thread_id")
    assert _indexes(second) == _INDEXES


def test_rows_an_older_build_writes_after_a_rollback_are_converted(store) -> None:
    """Case 4: the value rewrites run on every open, not only inside the guard."""
    _seed_pre_rename_store(store)
    assert _convert_in_a_fresh_process(store).returncode == 0
    analytics_db._reset_for_tests()
    conn = analytics_db.get_db()
    # An older build keeps writing the old names, positionally.
    conn.execute(
        "INSERT INTO product_events VALUES (?, ?, ?, ?, ?, ?)",
        [datetime.now(timezone.utc), "session", "started", "{}", "thr-3", "corsia"],
    )
    conn.execute(
        "INSERT INTO product_events VALUES (?, ?, ?, ?, ?, ?)",
        [datetime.now(timezone.utc), "context", "boundary_changed",
         json.dumps({"reason": "session_context_changed"}), "thr-4", "corsia"],
    )

    # Close before the next process opens the same file.
    analytics_db._reset_for_tests()
    assert _convert_in_a_fresh_process(store).returncode == 0
    reopened = analytics_db.get_db()

    assert reopened.execute(
        "SELECT category FROM product_events WHERE thread_id = 'thr-3'"
    ).fetchall() == [("thread",)]
    assert reopened.execute(
        "SELECT json_extract_string(properties, '$.reason') "
        "FROM product_events WHERE thread_id = 'thr-4'"
    ).fetchall() == [("thread_context_changed",)]


_DROPS = (
    "DROP INDEX IF EXISTS idx_pe_cat_act_ts",
    "DROP INDEX IF EXISTS idx_pe_proj_ts",
)
_FAIL = "SELECT no_such_column FROM product_events"


@pytest.mark.parametrize(
    ("failing_statements", "column_left"),
    [
        # The rename itself fails: the old column stays.
        ((*_DROPS, _FAIL), "session_id"),
        # The rename lands and the step fails before the indexes come back.
        ((*_DROPS, "ALTER TABLE product_events RENAME COLUMN session_id TO thread_id", _FAIL),
         "thread_id"),
    ],
    ids=["before-rename", "after-rename"],
)
def test_a_failure_inside_the_step_leaves_the_store_usable(
    store, monkeypatch, caplog, failing_statements, column_left
) -> None:
    """Case 5: a step that raises still publishes a connection, and the next open heals."""
    _seed_pre_rename_store(store)
    with monkeypatch.context() as patch:
        patch.setattr(analytics_db, "_RENAME_SQL", failing_statements)
        with caplog.at_level(logging.WARNING, logger="infra.analytics_db"):
            conn = analytics_db.get_db()

        assert conn is not None
        assert _columns(conn)[4] == (5, column_left)
        # Either layout still takes the positional insert both builds use.
        conn.execute(
            "INSERT INTO product_events VALUES (?, ?, ?, ?, ?, ?)",
            [datetime.now(timezone.utc), "session", "started", "{}", "thr-5", "corsia"],
        )
        assert conn.execute("SELECT count(*) FROM product_events").fetchone()[0] == 3
        # The drops ran before the failure, so both indexes are gone until the next open.
        assert _indexes(conn) == []
        assert any("conversion failed" in record.message for record in caplog.records)

    # The self-heal: with the real statements back, the next open converts and restores.
    analytics_db._reset_for_tests()
    healed = analytics_db.get_db()

    assert _columns(healed)[4] == (5, "thread_id")
    assert _indexes(healed) == _INDEXES
    assert healed.execute(
        "SELECT category FROM product_events WHERE thread_id = 'thr-5'"
    ).fetchall() == [("thread",)]


def test_the_conversion_beats_after_every_statement_and_batch(store, monkeypatch) -> None:
    """Startup's launchers fail a start with no progress for a minute; DuckDB never beats.

    One-row batches over the two seeded rows: three rename statements, two index builds,
    and at least two batches for each of the two value rewrites. Updating an indexed column
    moves the row to a new rowid, so the second rewrite can run one batch more. A second
    open has nothing to convert, so it runs no batch and beats nothing.
    """
    _seed_pre_rename_store(store)
    beats: list[int] = []
    monkeypatch.setattr(analytics_db.startup_progress, "beat", lambda **_kw: beats.append(1))
    monkeypatch.setattr(analytics_db, "_REWRITE_BATCH_ROWS", 1)

    conn = analytics_db.get_db()

    assert len(beats) >= 3 + 2 + 2 + 2
    assert conn.execute(
        "SELECT category FROM product_events WHERE action = 'started'"
    ).fetchall() == [("thread",)]
    assert json.loads(conn.execute(
        "SELECT properties FROM product_events WHERE action = 'boundary_changed'"
    ).fetchone()[0])["reason"] == "thread_context_changed"

    beats.clear()
    analytics_db._reset_for_tests()
    analytics_db.get_db()
    assert beats == []


def test_thread_id_filter_hits_the_column(store) -> None:
    """Case 6: an unrecognised filter key would silently query the properties JSON."""
    _seed_pre_rename_store(store)
    assert _convert_in_a_fresh_process(store).returncode == 0
    analytics_db._reset_for_tests()

    fragment, binds = analytics._filters_to_sql({"thread_id": "thr-1"})

    assert fragment == "thread_id = ?"
    assert binds == ["thr-1"]
    rows = analytics_db.get_db().execute(
        f"SELECT category FROM product_events WHERE {fragment}", binds
    ).fetchall()
    assert rows == [("context",)]
