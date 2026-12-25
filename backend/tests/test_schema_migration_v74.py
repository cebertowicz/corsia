"""Schema v74 adds the time an installed checkpoint's history ends at (#3196)."""

from __future__ import annotations


import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _columns(db) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(checkpoints)")}


def test_fresh_schema_has_the_checkpoint_through_at_column():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 234
        assert "through_at" in _columns(db)
