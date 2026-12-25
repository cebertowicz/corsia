"""Schema 233 -> 234 adds where a lead's review of the person's Activity stands."""

from __future__ import annotations

import sqlite3

from infra.activity_ranking_schema import ACTIVITY_RANKING_SQL
from infra.database_migrations import MIGRATIONS
from infra.migration_233_to_234_activity_reviews import COLUMNS, migrate_233_to_234
from infra.schema import SCHEMA_VERSION


def _columns(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(row[1:5]) for row in conn.execute("PRAGMA table_info(activity_rank_nudges)")]


def test_step_is_registered_and_current() -> None:
    assert SCHEMA_VERSION == 234
    assert MIGRATIONS[233] is migrate_233_to_234


def test_an_existing_scope_keeps_its_note_and_reads_as_never_reviewed() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE activity_rank_nudges (user_id TEXT NOT NULL, scope TEXT NOT NULL, "
                 "last_enqueued_at TEXT NOT NULL, seen_keys TEXT NOT NULL DEFAULT '[]', PRIMARY KEY (user_id, scope))")
    conn.execute("INSERT INTO activity_rank_nudges VALUES ('u', 's', '2026-12-01T00:00:00+00:00', '[\"task:1\"]')")
    migrate_233_to_234(conn)
    migrate_233_to_234(conn)
    assert conn.execute("SELECT * FROM activity_rank_nudges").fetchall() == [
        ("u", "s", "2026-12-01T00:00:00+00:00", '["task:1"]', *[None] * len(COLUMNS))]

    fresh = sqlite3.connect(":memory:")
    fresh.executescript(ACTIVITY_RANKING_SQL)
    assert _columns(conn) == _columns(fresh)


def test_database_without_the_table_is_left_alone() -> None:
    conn = sqlite3.connect(":memory:")
    migrate_233_to_234(conn)
    assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
