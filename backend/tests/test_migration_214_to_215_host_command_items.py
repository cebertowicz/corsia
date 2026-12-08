"""The lease saved-items migration matches a fresh database, keeps old leases listing none, and holds the list fixed."""

import sqlite3
from contextlib import closing

import pytest

from infra.database import initialize_schema
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS, migrate_to_current
from infra.migration_214_to_215_host_command_items import migrate_214_to_215
from infra.schema import SCHEMA_VERSION

_TRIGGERS = "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name='host_access_leases' ORDER BY name"


def _shape(db):
    return (
        sorted(tuple(row)[1:] for row in db.execute("PRAGMA table_info(host_access_leases)")),
        [tuple(row) for row in db.execute(_TRIGGERS)],
    )


def _at_214(db):
    initialize_schema(db)
    db.execute("DROP TRIGGER trg_host_access_lease_saved_items_immutable")
    db.execute("ALTER TABLE host_access_leases DROP COLUMN saved_items")
    db.execute("PRAGMA user_version = 214")
    db.execute(
        "INSERT INTO host_access_leases (id,root_thread_id,user_id,state,purpose,plan,requested_duration_seconds,"
        "application_hash,created_at,updated_at) VALUES ('old','thread','user','active','p','[\"s\"]',60,'h','t','t')"
    )
    db.commit()


def test_upgrade_from_214_matches_fresh_database_and_old_leases_list_none():
    assert SCHEMA_VERSION == 217
    assert MIGRATIONS[214] is migrate_214_to_215
    assert 214 in ADDITIVE_STEPS
    with closing(sqlite3.connect(":memory:")) as fresh, closing(sqlite3.connect(":memory:")) as old:
        initialize_schema(fresh)
        _at_214(old)
        assert "saved_items" not in [row[0] for row in _shape(old)[0]]
        result = migrate_to_current(old, SCHEMA_VERSION)
        assert (result.migrated, result.from_version, result.to_version) == (True, 214, 217)
        assert _shape(old) == _shape(fresh)
        assert old.execute("SELECT saved_items FROM host_access_leases WHERE id='old'").fetchone() == (None,)


def test_running_it_twice_changes_nothing():
    with closing(sqlite3.connect(":memory:")) as db:
        _at_214(db)
        migrate_214_to_215(db)
        once = list(db.iterdump())
        migrate_214_to_215(db)
        assert list(db.iterdump()) == once


def test_a_database_without_leases_is_left_alone():
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_214_to_215(db)
        assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)


@pytest.mark.parametrize("source", ["fresh", "migrated"])
def test_the_saved_items_list_can_never_change(source):
    with closing(sqlite3.connect(":memory:")) as db:
        if source == "fresh":
            initialize_schema(db)
            db.execute(
                "INSERT INTO host_access_leases (id,root_thread_id,user_id,state,purpose,plan,"
                "requested_duration_seconds,application_hash,created_at,updated_at,saved_items) "
                "VALUES ('old','thread','user','active','p','[\"s\"]',60,'h','t','t','[{\"label\":\"A\",\"name\":\"a\"}]')"
            )
        else:
            _at_214(db)
            migrate_214_to_215(db)
        for value in ('[{"label":"B","name":"b"}]', None):
            if source == "migrated" and value is None:
                continue
            with pytest.raises(sqlite3.IntegrityError, match="application is immutable"):
                db.execute("UPDATE host_access_leases SET saved_items=? WHERE id='old'", (value,))
        if source == "migrated":
            with pytest.raises(sqlite3.IntegrityError, match="application is immutable"):
                db.execute("UPDATE host_access_leases SET saved_items='[]' WHERE id='old'")
        db.execute("UPDATE host_access_leases SET state='revoked' WHERE id='old'")
