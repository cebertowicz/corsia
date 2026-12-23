"""The measure file migration is additive and rolls back through startup."""
import sqlite3
from contextlib import closing

import pytest

from infra.database_migrations import MIGRATIONS, MigrationError, migrate_to_current
from tests.v041_database import v041_database


def old_database():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE measure_definitions(owner_thread_id TEXT, file_path TEXT, file_sha256 TEXT, synced_at TEXT)")
    db.execute("CREATE TABLE sentinel(id TEXT PRIMARY KEY)")
    db.execute("INSERT INTO sentinel VALUES ('preserved')")
    db.execute("PRAGMA user_version=164")
    db.commit()
    return db


def test_the_counter_rebuild_keeps_totals_and_admits_the_new_counter():
    with closing(v041_database()) as db:
        before = [tuple(row) for row in db.execute("SELECT * FROM outcome_event_counters")]
        assert before
        migrate_to_current(db, 168)
        assert [tuple(row) for row in db.execute("SELECT * FROM outcome_event_counters")] == before
        db.execute("INSERT INTO outcome_event_counters(counter,event_name) VALUES ('identity_mismatch','example.done')")
        assert db.execute("PRAGMA user_version").fetchone()[0] == 168


def test_a_failure_after_the_counter_rebuild_rolls_back_the_table_and_version(monkeypatch):
    original = MIGRATIONS[167]

    def fail_after_rebuild(db):
        original(db)
        raise RuntimeError("injected migration failure")

    with closing(v041_database(version=167)) as db:
        monkeypatch.setitem(MIGRATIONS, 167, fail_after_rebuild)
        before = list(db.iterdump())
        with pytest.raises(MigrationError, match="injected migration failure"):
            migrate_to_current(db, 168)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == 167
