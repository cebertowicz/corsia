"""Data below the lowest registered upgrade step is refused before anything is touched."""

from __future__ import annotations

import sqlite3

import pytest

from infra import database_migrations
from infra.migration_plan import MigrationError, plan_steps

FLOOR = min(database_migrations.MIGRATIONS)


def test_the_floor_is_the_lowest_registered_step():
    steps = {7: None, 8: None}
    assert plan_steps(7, 9, steps) == [7, 8]
    with pytest.raises(MigrationError, match="can’t upgrade it. Your data wasn’t changed."):
        plan_steps(6, 9, steps)


def test_no_registered_steps_and_a_gap_above_the_floor_keep_their_own_message():
    for version, steps in ((1, {}), (8, {7: None})):
        with pytest.raises(MigrationError, match=f"no migration registered from schema version {version}"):
            plan_steps(version, 9, steps)


def test_startup_refuses_old_data_before_any_lock_backup_or_write(tmp_path):
    from infra.database import SchemaVersionError, initialize_schema

    path = tmp_path / "corsia.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE kept (value TEXT)")
    connection.execute("INSERT INTO kept VALUES ('keep me')")
    connection.execute(f"PRAGMA user_version={FLOOR - 1}")
    connection.commit()
    connection.close()
    before = path.read_bytes()
    connection = sqlite3.connect(path)
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(SchemaVersionError, match="from before CORSIA 0.4.1"):
            initialize_schema(connection)
    finally:
        connection.close()
    assert all(statement.startswith(("PRAGMA user_version", "SELECT")) for statement in statements), statements
    assert path.read_bytes() == before
    assert [entry.name for entry in tmp_path.iterdir()] == ["corsia.db"]
