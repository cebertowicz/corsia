"""The step-run queue is installed on existing and fresh databases."""

import sqlite3

from infra.database_migrations import MIGRATIONS
from infra.migration_218_to_219_step_script_runs import migrate_218_to_219
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION


def test_migration_and_fresh_schema_match():
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA_SQL)
    expected = list(db.execute("PRAGMA table_info(step_script_runs)"))
    db.execute("DROP TABLE step_script_runs")
    migrate_218_to_219(db)
    migrate_218_to_219(db)
    assert list(db.execute("PRAGMA table_info(step_script_runs)")) == expected
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='idx_step_script_runs_state_created'").fetchone()
    assert SCHEMA_VERSION == 219
    assert MIGRATIONS[218] is migrate_218_to_219
    db.close()
