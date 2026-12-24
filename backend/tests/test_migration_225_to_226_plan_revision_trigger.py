"""Schema 225 -> 226: every database ends with the plan revision trigger a fresh one has (#4147).

The databases here are the frozen canonical dev schemas 78 and 80 taken through the real
migration ladder. Today's step 105 -> 106 already writes the current trigger, so the long-lived
case is made by hand: the trigger is replaced with the text step 106 wrote before ``intent``,
``intent_node_id`` and ``later`` joined its column list, as on a database that passed 106 then.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infra.database import initialize_schema
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS, migrate_to_current
from infra.migration_225_to_226_plan_revision_trigger import (
    NODE_UPDATE_TRIGGER_226_SQL, migrate_225_to_226,
)
from infra.plan_aggregates_schema import NODE_AGGREGATE_INDEXES, NODE_UPDATE_TRIGGER_SQL, TOUCH_INDEXES
from infra.schema import SCHEMA_VERSION
from tests.plan_writer_authorizer import _original_connect

_FIXTURES = Path(__file__).parent / "fixtures"
_TRIGGER = "bump_plan_revision_node_update"
#: The column list step 105 -> 106 wrote from 2026-10-10 (#293) until #1255 added the intent columns.
_COLUMNS_AT_106 = (
    "id, plan_id, parent_id, order_key, kind, title, description, "
    "workflow_ref, workflow_version, workflow_step, difficulty, size, "
    "acceptance_criteria, checkpoint_exception, state, assignee, "
    "spawn_kind, owner_thread_id, executor_thread_id, spawned_thread_id, "
    "follow_up_of, requirements_revision, commitment_id, "
    "watchdog_budget_seconds, revision, created_at, updated_at, archived_at"
)
_TRIGGER_AT_106 = (
    f"CREATE TRIGGER {_TRIGGER} AFTER UPDATE OF {_COLUMNS_AT_106} ON plan_nodes BEGIN "
    "UPDATE plans SET revision=revision+1, updated_at=NEW.updated_at WHERE id=NEW.plan_id; END"
)


def _trigger_sql(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (_TRIGGER,)).fetchone()
    return None if row is None else row[0]


def _fresh_trigger() -> str | None:
    with closing(sqlite3.connect(":memory:")) as fresh:
        initialize_schema(fresh)
        return _trigger_sql(fresh)


def _long_lived(fixture: str, version: int) -> sqlite3.Connection:
    """The canonical schema upgraded to 225, then given the trigger step 106 wrote on 2026-10-10."""
    # A plain connection: these rows stand for stored data, not a plan write under test.
    db = _original_connect(":memory:")
    db.executescript((_FIXTURES / fixture).read_text(encoding="utf-8"))
    assert db.execute("PRAGMA user_version").fetchone()[0] == version
    migrate_to_current(db, 225)
    db.execute(f"DROP TRIGGER {_TRIGGER}")
    db.execute(_TRIGGER_AT_106)
    db.execute("INSERT INTO plans (id, owner_kind, owner_id, revision, created_at, updated_at) "
               "VALUES ('p-1', 'thread', 't-1', 1, '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
    db.execute("INSERT INTO plan_nodes (id, plan_id, order_key, kind, title, acceptance_criteria, commitment_id, "
               "state, revision, created_at, updated_at) VALUES ('n-1', 'p-1', 0, 'task', 'T', 'done when shown', "
               "'n-1', 'pending', 1, '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
    return db


def _revision(db: sqlite3.Connection) -> tuple[int, str]:
    return db.execute("SELECT revision, updated_at FROM plans WHERE id='p-1'").fetchone()


def _park(db: sqlite3.Connection) -> None:
    """A write that changes only ``later``: what the old trigger does not see."""
    db.execute("UPDATE plan_nodes SET later=1 WHERE id='n-1'")


def test_migration_is_wired_at_the_current_version() -> None:
    assert SCHEMA_VERSION == 233 and MIGRATIONS[225] is migrate_225_to_226 and 225 in ADDITIVE_STEPS


@pytest.mark.parametrize(("fixture", "version"), [("canonical_dev78.sql", 78), ("canonical_dev80_459.sql", 80)])
def test_a_long_lived_database_misses_a_later_change_until_the_step(fixture: str, version: int) -> None:
    db = _long_lived(fixture, version)
    before = _revision(db)
    _park(db)
    assert _revision(db) == before

    db.execute("UPDATE plan_nodes SET later=0 WHERE id='n-1'")
    migrate_225_to_226(db)
    assert _revision(db) == before
    # Exact text: SQLite keeps the statement as written, and the full-install tests compare it.
    assert _trigger_sql(db) == _fresh_trigger()

    _park(db)
    assert _revision(db)[0] == before[0] + 1


@pytest.mark.parametrize("column", ["intent", "intent_node_id", "later"])
def test_after_the_step_each_late_column_moves_the_plan(column: str) -> None:
    db = _long_lived("canonical_dev78.sql", 78)
    migrate_225_to_226(db)
    before = _revision(db)[0]
    value = 1 if column == "later" else "x"
    db.execute(f"UPDATE plan_nodes SET {column}=? WHERE id='n-1'", (value,))
    assert _revision(db)[0] == before + 1


def test_running_it_twice_is_harmless_and_a_database_without_plans_is_skipped() -> None:
    db = _long_lived("canonical_dev78.sql", 78)
    migrate_225_to_226(db)
    first = _trigger_sql(db)
    migrate_225_to_226(db)
    assert _trigger_sql(db) == first
    with closing(sqlite3.connect(":memory:")) as partial:
        migrate_225_to_226(partial)
        partial.execute("CREATE TABLE plan_nodes (id TEXT PRIMARY KEY, plan_id TEXT)")
        migrate_225_to_226(partial)
        assert partial.execute("SELECT count(*) FROM sqlite_master WHERE type='trigger'").fetchone()[0] == 0


def test_the_frozen_trigger_is_the_live_definition() -> None:
    """A change to the live trigger fails here until a new step carries the new text."""
    assert NODE_UPDATE_TRIGGER_226_SQL == NODE_UPDATE_TRIGGER_SQL


def test_the_indexes_step_106_writes_have_not_changed_since_it_landed() -> None:
    """Step 105 -> 106 creates these from the live constants with ``IF NOT EXISTS``, which never
    replaces an older definition. None has changed since 106 landed, so no rebuild is owed; a
    change to one fails here until a new step rebuilds it from its own frozen copy."""
    assert {name: " ".join(sql.split()) for name, sql in {**NODE_AGGREGATE_INDEXES, **TOUCH_INDEXES}.items()} == {
        "idx_plan_nodes_open": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_open "
        "ON plan_nodes(plan_id, parent_id, order_key) WHERE archived_at IS NULL AND folded = 0",
        "idx_plan_nodes_folded": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_folded "
        "ON plan_nodes(plan_id, parent_id, folded_at DESC, id) WHERE archived_at IS NULL AND folded = 1",
        "idx_plan_nodes_last_changed": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_last_changed "
        "ON plan_nodes(parent_id, own_last_changed) WHERE archived_at IS NULL",
        "idx_plan_nodes_recent": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_recent "
        "ON plan_nodes(plan_id, own_last_changed) WHERE archived_at IS NULL AND folded = 1",
        "idx_plan_nodes_stale": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_stale ON plan_nodes(plan_id) "
        "WHERE archived_at IS NULL AND folded = 1 AND state = 'pending'",
        "idx_plan_nodes_user_failed": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_user_failed "
        "ON plan_nodes(plan_id, own_last_changed) WHERE archived_at IS NULL AND state = 'failed' AND assignee = 'user'",
        "idx_plan_nodes_updated": "CREATE INDEX IF NOT EXISTS idx_plan_nodes_updated ON plan_nodes(updated_at)",
        "idx_plan_node_events_created": "CREATE INDEX IF NOT EXISTS idx_plan_node_events_created "
        "ON plan_node_events(created_at)",
        "idx_plan_node_attempts_selected": "CREATE INDEX IF NOT EXISTS idx_plan_node_attempts_selected "
        "ON plan_node_attempts(selected_at)",
        "idx_plan_node_attempts_released": "CREATE INDEX IF NOT EXISTS idx_plan_node_attempts_released "
        "ON plan_node_attempts(released_at) WHERE released_at IS NOT NULL",
    }
