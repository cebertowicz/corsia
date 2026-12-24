"""Schema 221 -> 222: the priceable-usage index is rebuilt to count chat-title calls."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import MIGRATIONS
from infra.migration_146_to_147_measure_breaks import _MIGRATION_INDEXES
from infra.migration_221_to_222_thread_title_usage_index import _CREATE_INDEX, migrate_221_to_222
from infra.schema import SCHEMA_VERSION

_INDEX = "idx_llm_usage_priceable_measurement_start"
# Checks the predicate this step froze; the live-contract plan check lives in the newest index migration's test.
_FROZEN_WHERE = _CREATE_INDEX.split("WHERE ", 1)[1]
_FIRST_ROW = f"SELECT MIN(created_at) FROM llm_usage WHERE {_FROZEN_WHERE}"


def _old_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(
        """
        CREATE TABLE llm_usage (
            id TEXT PRIMARY KEY, created_at TEXT, source TEXT, model TEXT,
            prompt_tokens INTEGER, completion_tokens INTEGER,
            cache_creation_tokens INTEGER, cache_read_tokens INTEGER, total_tokens INTEGER
        );
        """
    )
    db.execute(_MIGRATION_INDEXES["llm_usage"])  # the v147 predicate, as an existing install has it
    return db


def _plan(db: sqlite3.Connection) -> str:
    return " ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {_FIRST_ROW}"))


def _index_sql(db: sqlite3.Connection) -> str:
    return db.execute("SELECT sql FROM sqlite_master WHERE name=?", (_INDEX,)).fetchone()[0]


def test_migration_is_wired_at_the_current_version() -> None:
    assert SCHEMA_VERSION == 231 and MIGRATIONS[221] is migrate_221_to_222


def test_rebuild_lets_the_start_lookup_use_the_index() -> None:
    db = _old_db()
    assert "thread_title" not in _index_sql(db)
    assert _INDEX not in _plan(db)

    migrate_221_to_222(db)

    assert "thread_title" in _index_sql(db)
    assert _INDEX in _plan(db)


def test_running_it_twice_is_harmless() -> None:
    db = _old_db()
    migrate_221_to_222(db)
    first = _index_sql(db)
    migrate_221_to_222(db)
    assert _index_sql(db) == first
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE name=?", (_INDEX,)).fetchone()[0] == 1
