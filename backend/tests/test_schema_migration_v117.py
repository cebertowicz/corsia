"""Schema 116 -> 117: schedules may be model-free scripts."""

from __future__ import annotations

import sqlite3

import pytest

from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.doc_feedback_schema import DOC_FEEDBACK_SCHEMA_SQL
from infra.migration_116_to_117_script_schedules import migrate_116_to_117
from infra.migration_46_to_47_guidance_manifests import _GUIDANCE_47_DDL
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from infra.settings_schema import SETTINGS_SCHEMA_SQL
from keep_migration_fixture import add_registry_tables
from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041

_V116_TABLE = """
    CREATE TABLE automation_schedules (
        id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, scope_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('clock', 'cadence')),
        spec TEXT NOT NULL, next_run_at TEXT NOT NULL, last_run_at TEXT,
        runs INTEGER NOT NULL DEFAULT 0,
        max_runs INTEGER NOT NULL CHECK (max_runs > 0),
        state TEXT NOT NULL DEFAULT 'active'
            CHECK (state IN ('active', 'paused', 'cancelled', 'exhausted')),
        payload_json TEXT, created_by_actor TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_automation_schedules_due
        ON automation_schedules(state, next_run_at);
    CREATE INDEX idx_automation_schedules_scope
        ON automation_schedules(scope_id, next_run_at);
""" + _GUIDANCE_47_DDL[1] + ";"


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(automation_schedules)")]


def _indexes(db: sqlite3.Connection) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA index_list(automation_schedules)")}


def test_an_upgrade_keeps_schedules_and_admits_a_script() -> None:
    db = upgraded_v041()
    row = db.execute(
        "SELECT id,kind,runs,max_runs,script_path,running_since,noted_at FROM automation_schedules"
    ).fetchone()
    assert tuple(row) == ("schedule-1", "clock", 0, 1, None, None, None)
    db.execute(
        "INSERT INTO automation_schedules (id,thread_id,scope_id,kind,spec,"
        "next_run_at,max_runs,created_by_actor,created_at,updated_at) "
        "VALUES ('s2','t','w','script','300','n',1,'t','c','u')"
    )
    assert {"idx_automation_schedules_due", "idx_automation_schedules_scope"} <= _indexes(db)


def test_migrated_table_matches_a_fresh_database() -> None:
    assert_upgrade_matches_fresh("automation_schedules")


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_a_schedule_rejects_an_unknown_kind(build) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="kind"):
        build().execute(
            "INSERT INTO automation_schedules (id,thread_id,scope_id,kind,spec,"
            "next_run_at,max_runs,created_by_actor,created_at,updated_at) "
            "VALUES ('x','t','w','weekly','1','n',1,'t','c','u')"
        )
