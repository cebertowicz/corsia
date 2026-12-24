"""Schema v64 adds Mark read/unread to the presence row, additively and idempotently."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database

_SEEN = {"marked_read_at", "marked_unread_at"}


def _columns(db) -> dict[str, tuple]:
    return {row[1]: tuple(row[1:]) for row in db.execute("PRAGMA table_info(thread_presence)")}


def test_fresh_schema_is_the_current_version_with_the_seen_columns():
    assert SCHEMA_VERSION == 233
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert _SEEN <= set(_columns(db))


def test_an_upgrade_keeps_a_visit_and_its_seen_marks(tmp_path):
    assert_upgrade_matches_fresh("thread_presence")
    path = tmp_path / "seen-marks.db"
    with closing(v041_database(path)) as db:
        db.execute(
            "INSERT INTO thread_presence (user_id,thread_id,present,last_entered_at,"
            "last_exited_at,last_confirmed_at,updated_at,marked_read_at)"
            " VALUES ('user','thread-1',0,'2026-09-29T10:00:00','2026-09-29T10:05:00',"
            "'2026-09-29T10:00:00','2026-09-29T10:05:00','2026-09-29T10:06:00')"
        )
        db.commit()

    with closing(sqlite3.connect(path)) as db:
        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        kept = db.execute(
            "SELECT last_exited_at, marked_read_at, marked_unread_at FROM thread_presence"
        ).fetchall()
        assert kept == [("2026-09-29T10:05:00", "2026-09-29T10:06:00", None)]
