"""N85a automatic migration is additive, atomic and equivalent to fresh schema."""
from __future__ import annotations

import sqlite3
from contextlib import closing


from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


def test_startup_brings_review_requests_to_the_fresh_shape(tmp_path):
    assert_upgrade_matches_fresh("doc_review_requests")
    path = tmp_path / "reviews.db"
    v041_database(path).close()
    with closing(sqlite3.connect(path)) as db:
        initialize_schema(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT title FROM threads WHERE id='thread-1'").fetchone()[0] == "Conversation 1"
        columns = {r[1] for r in db.execute("PRAGMA table_info(doc_review_requests)")}
        assert columns == {"id", "artifact_id", "requester_kind", "requester_id", "reviewer_thread_id", "note", "client_ids", "node_id", "created_at", "fork_id", "state", "state_changed_at", "reason", "requesting_node_id"}
        indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='doc_review_requests' AND sql IS NOT NULL")}
        assert indexes == {"idx_doc_review_reviewer", "idx_doc_review_requests_reviewer"}
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
