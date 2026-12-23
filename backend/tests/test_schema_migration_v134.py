"""Schema v134 records when a suggestion's author was told its text changed."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import MIGRATIONS
from infra.migration_133_to_134_doc_stranded_suggestions import migrate_133_to_134
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.v041_database import upgraded_v041


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_comments)")]


def test_registered_as_its_step():
    assert SCHEMA_VERSION >= 134
    assert MIGRATIONS[133] is migrate_133_to_134


def test_an_upgraded_comment_was_never_notified_as_stranded():
    row = upgraded_v041().execute("SELECT body, stranded_notified_at FROM doc_comments WHERE id='comment-1'").fetchone()
    assert tuple(row) == ("Why here?", None)


def test_a_fresh_schema_lists_the_same_column():
    fresh = sqlite3.connect(":memory:")
    fresh.executescript(SCHEMA_SQL)

    assert "stranded_notified_at" in _columns(fresh)


def test_a_database_without_doc_comments_passes():
    db = sqlite3.connect(":memory:")

    migrate_133_to_134(db)

    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='doc_comments'").fetchone() is None
