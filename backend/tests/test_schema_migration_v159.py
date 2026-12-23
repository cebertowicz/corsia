"""Schema 158 -> 159: remove erroneous confinement from roots and parents."""

import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_158_to_159_unconfine_main_agents import migrate_158_to_159
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


def test_an_upgrade_keeps_a_confined_leaf_and_its_unconfined_parents():
    db = v041_database()
    try:
        for thread, parent, mode, dirs in (
            ("root", None, None, None),
            ("parent", "root", None, None),
            ("leaf", "parent", "untrusted", '[ "/leaf" ]'),
        ):
            db.execute(
                "INSERT INTO threads (id,user_id,spawned_by,confinement,confined_read_dirs,created_at,updated_at) "
                "VALUES (?,'u',?,?,?,'t','t')", (thread, parent, mode, dirs)
            )
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        rows = {row[0]: tuple(row)[1:] for row in db.execute(
            "SELECT id,confinement,confined_read_dirs FROM threads WHERE id NOT LIKE 'thread-%'")}
        assert rows == {"root": (None, None), "parent": (None, None), "leaf": ("untrusted", '[ "/leaf" ]')}
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
    finally:
        db.close()
    assert_upgrade_matches_fresh("threads")


def test_missing_table_or_columns_is_a_noop():
    with sqlite3.connect(":memory:") as db:
        migrate_158_to_159(db)
        db.execute("CREATE TABLE threads (id TEXT)")
        migrate_158_to_159(db)
