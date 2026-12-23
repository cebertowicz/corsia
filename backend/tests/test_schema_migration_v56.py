"""Schema v56 renames plan_nodes.workflow_commit to workflow_version."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.plan_writer_authorizer import raw_plan_seed
from tests.v041_database import v041_database


def _columns(db) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(plan_nodes)")}


def test_fresh_schema_names_the_workflow_version_column():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        columns = _columns(db)

    assert SCHEMA_VERSION == 230
    assert "workflow_version" in columns and "workflow_commit" not in columns


def test_an_upgrade_keeps_a_tasks_workflow_version(tmp_path):
    path = tmp_path / "workflow-version.db"
    with closing(v041_database(path)) as db:
        db.execute("UPDATE plan_nodes SET workflow_version='v3' WHERE id='node-1'")
        db.commit()

    with closing(sqlite3.connect(path)) as db:
        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        assert "workflow_version" in _columns(db) and "workflow_commit" not in _columns(db)
        assert db.execute("SELECT workflow_version FROM plan_nodes WHERE id='node-1'").fetchone() == ("v3",)
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated


def test_rename_keeps_stored_versions_and_is_idempotent():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE plan_nodes (id TEXT PRIMARY KEY, workflow_commit TEXT)")
        with raw_plan_seed(db):
            db.execute("INSERT INTO plan_nodes VALUES ('n1', 'abc123-dirty')")

        MIGRATIONS[55](db)
        MIGRATIONS[55](db)

        assert db.execute("SELECT workflow_version FROM plan_nodes").fetchone() == (
            "abc123-dirty",
        )
