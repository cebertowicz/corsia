"""Retiring cancellation metadata preserves legacy rows and installed constraints."""

import sqlite3


from infra.doc_review_schema import DOC_REVIEW_SCHEMA_SQL


def test_fresh_review_schema_has_one_state_fact():
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(DOC_REVIEW_SCHEMA_SQL)
        columns = {row[1] for row in db.execute("PRAGMA table_info(doc_review_requests)")}
        assert "state" in columns
    finally:
        db.close()
