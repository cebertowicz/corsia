"""Schema 145 -> 146: held comment-delivery lanes remain distinct."""
from __future__ import annotations

import sqlite3

from infra.migration_145_to_146_doc_feedback_delivery_policy import migrate_145_to_146
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database
import pytest


def _legacy_batches_sql() -> str:
    return """
        DROP INDEX idx_doc_feedback_batches_open;
        DROP INDEX idx_doc_feedback_batches_author;
        DROP INDEX idx_doc_feedback_batches_due;
        DROP TABLE doc_feedback_batches;
        CREATE TABLE doc_feedback_batches (
            id TEXT PRIMARY KEY,
            artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
            author_kind TEXT NOT NULL CHECK (author_kind IN ('agent','user')),
            author_id TEXT NOT NULL,
            recipient_id TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'open'
                CHECK (state IN ('open','delivered','undelivered')),
            opened_at TEXT NOT NULL,
            last_item_at TEXT NOT NULL,
            closes_at TEXT NOT NULL,
            closed_reason TEXT CHECK (
                closed_reason IS NULL OR closed_reason IN (
                    'submit','quiet','turn_end','send','leave','idle'
                )
            ),
            item_count INTEGER NOT NULL DEFAULT 0 CHECK (item_count >= 0),
            delivered_node_id TEXT REFERENCES plan_nodes(id),
            delivery_outcome TEXT CHECK (
                delivery_outcome IS NULL OR delivery_outcome IN ('node','ui','empty')
            ),
            undelivered_reason TEXT,
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            author_result_notified_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX idx_doc_feedback_batches_open
            ON doc_feedback_batches(author_kind, author_id, artifact_id, recipient_id)
            WHERE state='open';
        CREATE INDEX idx_doc_feedback_batches_due
            ON doc_feedback_batches(state, closes_at);
        CREATE INDEX idx_doc_feedback_batches_author
            ON doc_feedback_batches(author_kind, author_id, state, updated_at);
    """


def _open_batch_columns(connection: sqlite3.Connection) -> list[str]:
    return [row[2] for row in connection.execute("PRAGMA index_info(idx_doc_feedback_batches_open)")]


_BATCH = """INSERT INTO doc_feedback_batches
    (id, artifact_id, author_kind, author_id, recipient_id, delivery_policy, state,
     opened_at, last_item_at, closes_at, created_at, updated_at)
    VALUES (?, 'document-1', 'user', 'user', 'thread-1', ?, 'open', 't', 't', 't', 't', 't')"""


def test_an_upgraded_batch_table_takes_one_open_batch_per_delivery_policy() -> None:
    assert_upgrade_matches_fresh("doc_feedback_batches")
    db = v041_database()
    try:
        db.execute(_BATCH, ("batch-open", "immediate"))
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        assert db.execute("SELECT delivery_policy FROM doc_feedback_batches WHERE id='batch-open'").fetchone()[0] == "immediate"
        assert _open_batch_columns(db) == [
            "author_kind",
            "author_id",
            "artifact_id",
            "recipient_id",
            "delivery_policy",
        ]
        db.execute(_BATCH, ("batch-held", "document-held"))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(_BATCH, ("batch-again", "immediate"))
    finally:
        db.close()
