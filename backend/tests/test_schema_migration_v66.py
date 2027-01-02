"""Schema v66 deletes checkpoint state; schema v67 adds comment quote context."""

from __future__ import annotations


from contextlib import closing


from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_keeps_a_comments_anchor_context() -> None:
    with closing(v041_database()) as db:
        db.execute("UPDATE doc_comments SET anchor_prefix='before', anchor_suffix='after' WHERE id='comment-1'")
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        rows = db.execute("SELECT id, anchor_prefix, anchor_suffix FROM doc_comments ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [("comment-1", "before", "after"), ("comment-2", None, None)]
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
