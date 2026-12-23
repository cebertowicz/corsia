"""Review schema upgrades preserve legacy requests and ordinary batch identity."""

import sqlite3

import pytest

from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041, v041_database


def test_an_upgrade_keeps_review_requests_and_one_open_batch_per_reviewer():
    from infra.database_migrations import migrate_to_current
    from infra.schema import SCHEMA_VERSION

    batch = (
        "INSERT INTO doc_feedback_batches(id,artifact_id,author_kind,author_id,recipient_id,state,"
        "opened_at,last_item_at,closes_at,created_at,updated_at) "
        "VALUES (?,'document-1','agent','thread-2','thread-1','open','t','t','t','t','t')"
    )
    db = v041_database()
    try:
        db.execute(batch, ("open-batch",))
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        rows = db.execute("SELECT id,node_id,fork_id,state FROM doc_review_requests").fetchall()
        assert [tuple(row) for row in rows] == [("review-1", None, None, "handed_back")]
        assert db.execute("SELECT state FROM doc_feedback_batches WHERE id='open-batch'").fetchone()[0] == "open"
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(batch, ("duplicate",))
    finally:
        db.close()


def test_fresh_and_upgraded_review_tables_match_and_refuse_bad_values():
    assert_upgrade_matches_fresh("doc_review_requests", "doc_feedback_batches")
    for connection in (fresh_database(), upgraded_v041()):
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,reviewer_thread_id,client_ids,created_at) "
            "VALUES ('new','doc','agent','requester','reviewer','[]','now')",
        )
        row = connection.execute("SELECT state,node_id FROM doc_review_requests WHERE id='new'").fetchone()
        assert tuple(row) == ("handed_back", None)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE doc_review_requests SET state='unknown'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE doc_review_requests SET client_ids='{}'")
        connection.close()
