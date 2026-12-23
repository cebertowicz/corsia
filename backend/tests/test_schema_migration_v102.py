"""Schema 101 -> 102: the reviewer index."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_101_to_102_reviewer_awareness import migrate_101_to_102
from infra.schema import SCHEMA_VERSION
from tests.v041_database import upgraded_v041


def test_an_upgraded_database_has_the_reviewer_index():
    with closing(upgraded_v041()) as db:
        columns = [r[2] for r in db.execute("PRAGMA index_info(idx_doc_review_requests_reviewer)")]
        assert columns == ["reviewer_thread_id", "created_at"]
