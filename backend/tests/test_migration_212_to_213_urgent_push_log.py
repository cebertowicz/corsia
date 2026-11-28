"""Schema 212 -> 213: the urgent push send log, added in place with every existing row kept."""
from __future__ import annotations

import sqlite3

import pytest

from infra.migration_212_to_213_urgent_push_log import migrate_212_to_213


def test_a_full_v212_install_takes_the_step_and_ends_where_a_fresh_install_starts():
    from infra.database import initialize_schema
    from infra.database_migrations import MIGRATIONS, migrate_to_current
    from infra.schema import SCHEMA_VERSION

    assert SCHEMA_VERSION == 213 and MIGRATIONS[212] is migrate_212_to_213
    fresh = sqlite3.connect(":memory:")
    initialize_schema(fresh)
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    db.execute("DROP TABLE urgent_push_log")
    db.execute("INSERT INTO settings (key, value, updated_at) VALUES ('kept', '1', 't')")
    db.execute("PRAGMA user_version=212")
    db.commit()

    result = migrate_to_current(db, SCHEMA_VERSION)

    assert (result.migrated, result.from_version, result.to_version) == (True, 212, 213)
    schema = "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    def shape(conn):  # the stored text keeps each DDL's own indentation; the shape is what must match
        return [(kind, name, table, " ".join((sql or "").split())) for kind, name, table, sql in conn.execute(schema).fetchall()]

    assert shape(db) == shape(fresh)
    assert db.execute("SELECT value FROM settings WHERE key='kept'").fetchone()[0] == "1"
    migrate_212_to_213(db)  # a second run changes nothing
    assert not migrate_to_current(db, SCHEMA_VERSION).migrated


def test_the_table_takes_only_the_six_results():
    db = sqlite3.connect(":memory:")
    migrate_212_to_213(db)
    for outcome in ("sent", "held", "no_device", "failed", "refused", "declined"):
        db.execute("INSERT INTO urgent_push_log (created_at, outcome) VALUES ('t', ?)", (outcome,))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO urgent_push_log (created_at, outcome) VALUES ('t', 'queued')")
