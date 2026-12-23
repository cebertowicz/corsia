"""Schema 123 -> 124: an existing database converges on the current ``threads`` shape."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_123_to_124_drop_title_source import migrate_123_to_124
from infra.schema import SCHEMA_VERSION
from tests.v041_database import upgraded_v041


def _threads_columns(db: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(row[1], row[2]) for row in db.execute("PRAGMA table_info(threads)")]


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    return db


def _wound_back_to_v123() -> sqlite3.Connection:
    """A fresh current database wound back to its schema-123 shape, with one thread."""
    db = _fresh()
    db.execute("ALTER TABLE threads ADD COLUMN title_source TEXT DEFAULT 'auto'")
    db.execute("PRAGMA user_version=123")
    db.execute(
        "INSERT INTO threads(id,user_id,title,title_source,created_at,updated_at) "
        "VALUES ('t1','u','Fixing the picker','auto','t','t')"
    )
    db.commit()
    return db


def test_the_step_is_registered_at_123() -> None:
    assert SCHEMA_VERSION == 230
    assert MIGRATIONS[123] is migrate_123_to_124


def test_an_upgrade_keeps_every_thread_and_its_title() -> None:
    with closing(upgraded_v041()) as db:
        assert [tuple(row) for row in db.execute("SELECT id,title FROM threads ORDER BY id")] == [
            ("thread-1", "Conversation 1"), ("thread-2", "Conversation 2"),
        ]


def test_the_step_is_safe_to_run_again() -> None:
    with closing(_fresh()) as fresh, closing(_wound_back_to_v123()) as db:
        migrate_123_to_124(db)
        migrate_123_to_124(db)
        assert _threads_columns(db) == _threads_columns(fresh)


def test_an_upgraded_threads_table_has_the_fresh_columns_and_stays_there() -> None:
    with closing(_fresh()) as fresh, closing(upgraded_v041()) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert sorted(_threads_columns(db)) == sorted(_threads_columns(fresh))
        assert "title_source" not in dict(_threads_columns(db))
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
