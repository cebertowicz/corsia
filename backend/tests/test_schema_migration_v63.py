"""Schema v63 adds the thread update index, additively and idempotently."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041

_OBJECTS = (
    "thread_updates",
    "idx_thread_updates_thread_time",
    "idx_thread_updates_thread_seq",
    "idx_thread_updates_node",
)


def _shape(db) -> dict[str, str]:
    marks = ",".join("?" for _ in _OBJECTS)
    return {
        name: " ".join(sql.split())
        for name, sql in db.execute(
            f"SELECT name, sql FROM sqlite_master WHERE name IN ({marks})", _OBJECTS,
        )
    }


def test_fresh_schema_is_the_current_version_with_the_update_index():
    assert SCHEMA_VERSION == 233
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert set(_shape(db)) == set(_OBJECTS)


def test_an_upgrade_has_the_fresh_update_index_and_keeps_its_rows():
    assert_upgrade_matches_fresh("thread_updates")
    with closing(upgraded_v041()) as db, closing(sqlite3.connect(":memory:")) as fresh:
        initialize_schema(fresh)
        assert set(_shape(db)) == set(_shape(fresh)) == set(_OBJECTS)
        rows = db.execute("SELECT thread_id, kind, source_id FROM thread_updates").fetchall()
        assert [tuple(row) for row in rows] == [("thread-1", "marked", "message-2")]
