"""Schema 104 -> 105: when a continuity entry was last reviewed."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_104_to_105_review_time import migrate_104_to_105
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def _columns(db) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(continuity_entries)")]


def test_an_upgraded_database_has_the_review_time_column():
    with closing(upgraded_v041()) as db:
        assert "reviewed_at" in _columns(db)
    assert_upgrade_matches_fresh("continuity_entries")


def test_migration_keeps_rows_and_is_safe_to_repeat(tmp_path):
    with closing(sqlite3.connect(tmp_path / "fresh.db")) as db:
        initialize_schema(db)
        before = _columns(db)
        migrate_104_to_105(db)
        assert _columns(db) == before
