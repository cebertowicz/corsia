"""Schema v135 records whether a suggestion's decision settled several suggestions at once."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_134_to_135_doc_decision_bulk import migrate_134_to_135
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.v041_database import v041_database


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_comments)")]


def test_registered_as_the_current_step():
    assert SCHEMA_VERSION >= 135
    assert MIGRATIONS[134] is migrate_134_to_135


def test_an_upgraded_decision_from_before_the_flag_stays_unknown():
    db = v041_database()
    db.execute("UPDATE doc_comments SET decision='accepted', decided_in_bulk=NULL WHERE id='comment-1'")
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    # A decision made before the flag existed was never recorded as bulk or single, so it reads NULL.
    row = db.execute("SELECT decision, decided_in_bulk FROM doc_comments WHERE id='comment-1'").fetchone()
    assert tuple(row) == ("accepted", None)


def test_a_fresh_schema_lists_the_same_column():
    fresh = sqlite3.connect(":memory:")
    fresh.executescript(SCHEMA_SQL)

    assert "decided_in_bulk" in _columns(fresh)


def test_a_database_without_doc_comments_passes():
    db = sqlite3.connect(":memory:")

    migrate_134_to_135(db)

    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='doc_comments'").fetchone() is None
