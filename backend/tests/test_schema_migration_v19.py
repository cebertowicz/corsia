"""Retiring derived summary search preserves stored history and checkpoint search."""

from contextlib import closing
import sqlite3


from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _legacy_objects(db):
    return db.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'summaries_fts%' ORDER BY name"
    ).fetchall()


def test_fresh_schema_has_no_legacy_summary_index():
    with closing(sqlite3.connect(":memory:")) as db:
        assert initialize_schema(db)
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert _legacy_objects(db) == []
