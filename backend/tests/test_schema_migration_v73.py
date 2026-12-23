"""Schema v73 adds durable edit feedback and explicit delivery outcomes."""

from __future__ import annotations

from tests.schema_rewind import rewind_to_v88_policy

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_72_to_73_doc_edit_feedback import migrate_72_to_73
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041, v041_database


def _columns(db, table: str) -> set[str]:
    return {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})")}


def test_fresh_schema_is_v73_with_edit_items_and_delivery_outcome():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)

        assert SCHEMA_VERSION == 230
        assert "delivery_outcome" in _columns(db, "doc_feedback_batches")
        assert {
            "batch_id",
            "actor_display",
            "prior_segments_diff",
            "baseline_sha256",
            "baseline_text",
            "latest_sha256",
            "latest_text",
            "save_count",
            "first_at",
            "last_at",
        } <= _columns(db, "doc_feedback_edit_items")


def test_an_upgrade_keeps_a_feedback_batch_and_its_edit():
    assert_upgrade_matches_fresh("doc_feedback_batches", "doc_feedback_edit_items")
    with closing(v041_database()) as db:
        edits = [tuple(row) for row in db.execute("SELECT * FROM doc_feedback_edit_items")]
        migrate_to_current(db, SCHEMA_VERSION)

        assert [tuple(row) for row in db.execute("SELECT * FROM doc_feedback_edit_items")] == edits
        assert [tuple(row) for row in db.execute("SELECT id, delivery_outcome FROM doc_feedback_batches")] == [("batch-1", "ui")]
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated


def test_an_upgraded_document_schema_leaves_plain_comments_undecided():
    assert_upgrade_matches_fresh("doc_comments", "doc_feedback_batch_items", "doc_comment_thread_views")
    with closing(upgraded_v041()) as db:
        rows = db.execute("SELECT id, replacement, decision, decided_at FROM doc_comments ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [("comment-1", None, None, None), ("comment-2", None, None, None)]
