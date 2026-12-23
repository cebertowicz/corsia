"""Review schema upgrades preserve legacy requests and ordinary batch identity."""

import sqlite3

import pytest

from infra.migration_132_to_133_review_forks import migrate_132_to_133
from infra.migration_139_to_140_review_requesting_node import migrate_139_to_140
from test_doc_review_requests import request, review_env  # noqa: F401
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


def test_migrated_legacy_request_with_a_closed_node_is_listed_as_ended_without_comments(review_env):
    from doceditor import review_requests
    from plans import public

    db, aid = review_env
    row = review_requests.escalate_fork(db, request(db, aid)["id"])
    public.transition_node(row["node_id"], "closed", db=db)
    db.commit()
    _as_legacy_132(db, row)
    listed = review_requests.for_document(db, aid)
    assert [(item["id"], item["state"], item["outcome"], item["comment_count"]) for item in listed] == [
        (row["id"], "handed_back", "ended_without_comments", 0)]


def test_migrated_legacy_answered_request_keeps_its_comments_and_leaves_the_list(review_env):
    from doceditor import review_feedback, review_requests
    from doceditor.review_lifecycle import request_comment_count
    from infra.database import write_transaction
    from test_doc_review_requests import fork_comment

    db, aid = review_env
    row = request(db, aid)
    fork_comment(db, aid, row["id"])
    with write_transaction(db, scope="test_legacy_answered_review"):
        review_feedback.submit_fork_feedback(db, row["id"], "reviewer", aid)
    batch = db.execute("SELECT id FROM doc_feedback_batches WHERE state='delivered'").fetchone()["id"]
    _as_legacy_132(db, row, answered_batch_id=batch)
    migrated = db.execute("SELECT * FROM doc_review_requests WHERE id=?", (row["id"],)).fetchone()
    assert migrated["state"] == "submitted"
    assert request_comment_count(db, migrated) == 1
    assert review_requests.for_document(db, aid) == []


def _as_legacy_132(db, row, *, answered_batch_id=None):
    """Rebuild the table as schema 132 stored this request, then run the real migration."""
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("DROP TABLE doc_review_requests")
    db.execute(
        "CREATE TABLE doc_review_requests ("
        "id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL REFERENCES artifact_identities(id), "
        "requester_kind TEXT NOT NULL, requester_id TEXT NOT NULL, "
        "reviewer_thread_id TEXT NOT NULL REFERENCES threads(id), note TEXT, client_ids TEXT NOT NULL, "
        "node_id TEXT REFERENCES plan_nodes(id), cancelled_at TEXT, "
        "answered_batch_id TEXT REFERENCES doc_feedback_batches(id), created_at TEXT NOT NULL, "
        "CHECK (cancelled_at IS NULL OR answered_batch_id IS NULL))"
    )
    db.execute(
        "INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,reviewer_thread_id,"
        "note,client_ids,node_id,answered_batch_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (row["id"], row["artifact_id"], row["requester_kind"], row["requester_id"], row["reviewer_thread_id"],
         row["note"], row["client_ids"], row["node_id"], answered_batch_id, row["created_at"]),
    )
    migrate_132_to_133(db)
    db.execute("PRAGMA foreign_keys=ON")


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
