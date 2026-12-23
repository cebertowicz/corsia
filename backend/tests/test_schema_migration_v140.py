"""Schema 139 -> 140: a review request names the task its requester was on."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_139_to_140_review_requesting_node import migrate_139_to_140
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def _columns(db) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_review_requests)")]


def _dev_139() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    db.execute("ALTER TABLE doc_review_requests DROP COLUMN requesting_node_id")
    db.execute("PRAGMA user_version=139")
    db.commit()
    return db


def test_v140_registers_the_requesting_node_step() -> None:
    assert SCHEMA_VERSION == 230
    assert MIGRATIONS[139] is migrate_139_to_140


def test_a_fresh_database_has_the_column() -> None:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    assert "requesting_node_id" in _columns(db)


def test_an_upgraded_database_has_the_column() -> None:
    assert_upgrade_matches_fresh("doc_review_requests")
    with closing(upgraded_v041()) as db:
        row = db.execute("SELECT id, requesting_node_id FROM doc_review_requests").fetchone()
        assert tuple(row) == ("review-1", None)
