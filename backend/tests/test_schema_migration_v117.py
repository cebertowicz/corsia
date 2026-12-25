"""Schema 116 -> 117: schedules may be model-free scripts."""

from __future__ import annotations

import sqlite3

import pytest

from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041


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
