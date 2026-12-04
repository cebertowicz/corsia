"""Schema 218: the Activity queue's person-commented-documents index exists everywhere.

The queue's Notifications read lists the documents the person has ever commented on, on
every poll. Until step 218 that list was built by looking every one of those comments up in
``doc_comments`` and sorting the result again, because the only partial index over the
person's comments is keyed on time. The step adds the index keyed on document, and the read
now asks for it by name.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing

from doceditor.activity_reply_rows import _person_documents
from infra.database import initialize_schema
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS
from infra.doc_comments_schema import USER_COMMENTS_BY_ARTIFACT_INDEX_SQL
from infra.migration_217_to_218_user_comment_artifact_index import migrate_217_to_218
from infra.schema import SCHEMA_VERSION

_INDEX = "idx_doc_comments_user_artifact"


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    return db


def _index_sql(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (_INDEX,)).fetchone()
    return row[0] if row else None


def test_the_step_is_registered_at_217() -> None:
    assert SCHEMA_VERSION == 218
    assert MIGRATIONS[217] is migrate_217_to_218
    assert 217 in ADDITIVE_STEPS, "an index-only step never branches on data"


def test_the_step_adds_the_index_a_fresh_schema_has_and_runs_twice() -> None:
    with closing(_fresh()) as fresh, closing(_fresh()) as db:
        expected = _index_sql(fresh)
        assert expected and _INDEX in USER_COMMENTS_BY_ARTIFACT_INDEX_SQL

        db.execute(f"DROP INDEX {_INDEX}")
        db.execute("PRAGMA user_version=217")
        assert _index_sql(db) is None

        migrate_217_to_218(db)
        migrate_217_to_218(db)
        assert _index_sql(db) == expected


def test_the_queue_read_walks_the_index_instead_of_the_table() -> None:
    """The read is one covering walk of the person's rows: no table lookup, no re-sort."""
    with closing(_fresh()) as db:
        db.executemany(
            "INSERT INTO doc_comments(id,artifact_id,author,author_kind,body,created_at,updated_at) "
            "VALUES (?,?,?,?,'text','t','t')",
            [('c1', 'b', 'Person', 'user'), ('c2', 'a', 'Person', 'user'),
             ('c3', 'b', 'Person', 'user'), ('c4', 'c', 'Agent', 'agent')],
        )
        statements: list[str] = []
        db.set_trace_callback(statements.append)
        try:
            assert _person_documents(db) == ['a', 'b']
        finally:
            db.set_trace_callback(None)
        assert len(statements) == 1, statements
        steps = [row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + statements[0])]
        assert any('USING COVERING INDEX' in step and _INDEX in step for step in steps), steps
        assert not any('SCAN doc_comments' in step and 'USING' not in step for step in steps), steps
        assert not any('TEMP B-TREE' in step for step in steps), steps
