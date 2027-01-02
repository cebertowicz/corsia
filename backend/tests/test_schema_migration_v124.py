"""Schema 123 -> 124: an existing database converges on the current ``threads`` shape."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import upgraded_v041


def _threads_columns(db: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(row[1], row[2]) for row in db.execute("PRAGMA table_info(threads)")]


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    return db


def test_an_upgrade_keeps_every_thread_and_its_title() -> None:
    with closing(upgraded_v041()) as db:
        assert [tuple(row) for row in db.execute("SELECT id,title FROM threads ORDER BY id")] == [
            ("thread-1", "Conversation 1"), ("thread-2", "Conversation 2"),
        ]


def test_an_upgraded_threads_table_has_the_fresh_columns_and_stays_there() -> None:
    with closing(_fresh()) as fresh, closing(upgraded_v041()) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert sorted(_threads_columns(db)) == sorted(_threads_columns(fresh))
        assert "title_source" not in dict(_threads_columns(db))
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
