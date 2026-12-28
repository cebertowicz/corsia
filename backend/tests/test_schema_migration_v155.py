"""Schema 154 -> 155: each thread's write-once launch confinement."""
from __future__ import annotations

import sqlite3

import pytest

from infra import thread_confinement
from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041, v041_database


def _upgraded_with_confinement(mode, dirs) -> sqlite3.Connection:
    """An upgrade of a database whose second thread stores this confinement."""
    db = v041_database()
    db.execute("UPDATE threads SET spawned_by='thread-1',confinement=?,confined_read_dirs=? WHERE id='thread-2'", (mode, dirs))
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    return db


def test_an_upgrade_leaves_existing_threads_unconfined_and_matches_fresh() -> None:
    assert_upgrade_matches_fresh("threads", "event_route_decisions")
    db = upgraded_v041()
    try:
        assert thread_confinement.read_dirs("thread-1", db) is None
        assert thread_confinement.read_dirs("thread-2", db) is None
        assert migrate_to_current(db, SCHEMA_VERSION).migrated is False
    finally:
        db.close()


def test_a_damaged_confinement_still_refuses_launch_after_an_upgrade() -> None:
    from subagents.cc_confinement import ConfinementRefused, launch_confinement

    db = _upgraded_with_confinement("untrusted", "not json")
    try:
        with pytest.raises(ConfinementRefused):
            launch_confinement("thread-2", None, db)
    finally:
        db.close()


@pytest.mark.parametrize(("mode", "dirs"), [
    ("admin", '["/x"]'),
    ("1", '["/x"]'),
    ("untrusted", "[]"),
    ("untrusted", None),
])
def test_an_unknown_or_malformed_confinement_refuses_launch(mode, dirs) -> None:
    from subagents.cc_confinement import ConfinementRefused, launch_confinement

    db = _upgraded_with_confinement(mode, dirs)
    try:
        with pytest.raises(ConfinementRefused):
            launch_confinement("thread-2", None, db)
    finally:
        db.close()


def test_confinement_is_written_once_and_a_damaged_record_fails_closed() -> None:
    db = sqlite3.connect(":memory:")
    try:
        initialize_schema(db)
        db.execute("INSERT INTO users (id,password_hash,created_at,password_changed_at) VALUES ('u','x','t','t')")
        db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('w','u','t','t','t')")
        thread_confinement.record(db, "w", "untrusted", ("/tmp/a",))
        assert thread_confinement.read_dirs("w", db) == ("/tmp/a",)
        with pytest.raises(ValueError, match="already has a confinement"):
            thread_confinement.record(db, "w", "untrusted", ("/",))
        with pytest.raises(ValueError, match="only an untrusted confinement"):
            thread_confinement.record(db, "w", "untrusted", ())
        db.execute("UPDATE threads SET confined_read_dirs='not json' WHERE id='w'")
        with pytest.raises(thread_confinement.ConfinementRecordDamaged):
            thread_confinement.read_dirs("w", db)
        db.execute("UPDATE threads SET confinement='other', confined_read_dirs='[\"/tmp/a\"]' WHERE id='w'")
        with pytest.raises(thread_confinement.ConfinementRecordDamaged):
            thread_confinement.read_dirs("w", db)
    finally:
        db.close()
