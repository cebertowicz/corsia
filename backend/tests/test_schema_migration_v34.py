"""Schema v34 adds the bounded thread-checkpoint listing index."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _indexes(db) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA index_list(checkpoints)")}


def test_fresh_schema_has_checkpoint_listing_index():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 235
        assert "checkpoints_listing" in _indexes(db)
