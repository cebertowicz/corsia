"""Schema v46: every selected placement mark carries the fork's answer."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def _entry(db, entry_id: int, state: str | None, detail: str | None) -> None:
    db.execute(
        "INSERT INTO continuity_entries (thread_id,history_epoch,entry_id,field,body,"
        "revision,created_at,updated_at,placement_state,placement_revision,"
        "placement_detail) VALUES ('t',0,?,'decisions','{}',1,'x','x',?,?,?)",
        (entry_id, state, 1 if state else None, detail),
    )


def _mark(db, entry_id: int) -> tuple:
    return db.execute(
        "SELECT placement_state,placement_revision,placement_detail "
        "FROM continuity_entries WHERE entry_id=?", (entry_id,),
    ).fetchone()


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 231


def test_an_upgrade_keeps_an_entrys_placement_answer(tmp_path):
    path = tmp_path / "placement-answers.db"
    with closing(v041_database(path)) as db:
        db.execute(
            "INSERT INTO threads (id, user_id, created_at, updated_at) VALUES ('t', 'u', 'x', 'x')"
        )
        _entry(db, 1, "selected", "checkpoint:cp-0")
        _entry(db, 2, None, None)
        db.commit()

    with closing(sqlite3.connect(path)) as db:
        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        assert _mark(db, 1) == ("selected", 1, "checkpoint:cp-0")
        assert _mark(db, 2) == (None, None, None)
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
