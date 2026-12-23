"""Schema v135 records whether a suggestion's decision settled several suggestions at once."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.v041_database import v041_database


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(doc_comments)")]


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
