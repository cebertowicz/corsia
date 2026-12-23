"""Schema v49: a pane view keeps one mark, ``seen_through``."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database

_SEEN = "2026-09-24T10:00:00.000000+00:00"


def _columns(db) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(plan_pane_views)")}


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 231


def test_an_upgrade_keeps_every_plan_view_with_one_mark(tmp_path):
    path = tmp_path / "pane-view-one-mark.db"
    with closing(v041_database(path)) as db:
        db.execute("INSERT INTO plan_pane_views (user_id,thread_id,seen_through,updated_at) VALUES ('u','thread-1',?,'x')", (_SEEN,))
        db.commit()

    with closing(sqlite3.connect(path)) as db:
        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        assert "folded_through" not in _columns(db)
        assert db.execute("SELECT user_id, thread_id, seen_through FROM plan_pane_views").fetchall() == [
            ("u", "thread-1", _SEEN),
        ]
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
