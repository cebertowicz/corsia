"""Schema 145 -> 146: held comment-delivery lanes remain distinct."""
from __future__ import annotations

import sqlite3

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database
import pytest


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
