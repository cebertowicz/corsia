"""Schema 126 -> 127: the corrections scan's index on user comments by time lands on an existing database."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from tests.v041_database import upgraded_v041

_INDEX = "idx_doc_comments_user_created"


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    return db


def _index_sql(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (_INDEX,)).fetchone()
    return row[0] if row else None


def test_an_upgraded_database_has_the_index_a_fresh_schema_has() -> None:
    with closing(_fresh()) as fresh, closing(upgraded_v041()) as db:
        assert _index_sql(db) == _index_sql(fresh) is not None
