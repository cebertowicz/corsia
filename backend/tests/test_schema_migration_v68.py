"""Schema 67 migration adds managed-process handles and preserves existing state."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def _tables(db: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def test_an_upgraded_database_has_the_managed_process_tables_and_its_settings() -> None:
    assert_upgrade_matches_fresh("managed_process_handles", "managed_process_retirements")
    with closing(upgraded_v041()) as db:
        assert {
            "managed_process_handles",
            "managed_process_retirements",
        } <= _tables(db)
        assert db.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()[0] == '"America/Denver"'
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
