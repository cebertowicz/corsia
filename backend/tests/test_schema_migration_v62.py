"""Schema v62 removes the unreadable unbound-human metadata index."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION

_INDEX = "idx_messages_unbound_human_unreadable"


def _has_index(db) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (_INDEX,),
    ).fetchone() is not None


def test_fresh_schema_does_not_create_the_removed_index():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 235
        assert not _has_index(db)
