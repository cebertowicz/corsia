"""Schema 101 -> 102: the reviewer index."""
from __future__ import annotations

from contextlib import closing

from tests.v041_database import upgraded_v041


def test_an_upgraded_database_has_the_reviewer_index():
    with closing(upgraded_v041()) as db:
        columns = [r[2] for r in db.execute("PRAGMA index_info(idx_doc_review_requests_reviewer)")]
        assert columns == ["reviewer_thread_id", "created_at"]
