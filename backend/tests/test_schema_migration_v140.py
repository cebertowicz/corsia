"""Schema 139 -> 140: a review request names the task its requester was on."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def _columns(db) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_review_requests)")]


def test_a_fresh_database_has_the_column() -> None:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    assert "requesting_node_id" in _columns(db)


def test_an_upgraded_database_has_the_column() -> None:
    assert_upgrade_matches_fresh("doc_review_requests")
    with closing(upgraded_v041()) as db:
        row = db.execute("SELECT id, requesting_node_id FROM doc_review_requests").fetchone()
        assert tuple(row) == ("review-1", None)
