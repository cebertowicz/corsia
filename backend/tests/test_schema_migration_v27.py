"""Schema v27 lets a plan node end as closed, and rewrites nothing else."""

from __future__ import annotations

import sqlite3

import pytest

from tests.plan_writer_authorizer import raw_plan_seed
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


def test_an_upgrade_admits_closed_and_preserves_every_row() -> None:
    from infra.database_migrations import migrate_to_current
    from infra.schema import SCHEMA_VERSION

    assert_upgrade_matches_fresh("plan_nodes", "plan_node_dependencies")
    db = v041_database()
    try:
        db.execute(
            "INSERT INTO plan_node_dependencies (node_id,depends_on_node_id,created_at) VALUES ('node-2','node-1','t0')"
        )
        db.commit()
        revision = db.execute("SELECT revision FROM plans WHERE id='plan-1'").fetchone()[0]
        migrate_to_current(db, SCHEMA_VERSION)

        # Every row survives, and no step bumped the plan: a bump here would
        # invalidate every expected_revision in flight.
        assert [
            (row["id"], row["title"], row["state"], row["revision"])
            for row in db.execute("SELECT * FROM plan_nodes ORDER BY id")
        ] == [("node-1", "Task 1", "active", 1), ("node-2", "Task 2", "pending", 1)]
        assert db.execute("SELECT revision FROM plans WHERE id='plan-1'").fetchone()[0] == revision
        assert tuple(db.execute(
            "SELECT node_id,depends_on_node_id FROM plan_node_dependencies"
        ).fetchone()) == ("node-2", "node-1")
        assert db.execute("PRAGMA foreign_key_check(plan_node_dependencies)").fetchall() == []

        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET state='closed' WHERE id='node-2'")
        assert db.execute("SELECT state FROM plan_nodes WHERE id='node-2'").fetchone()["state"] == "closed"
        with pytest.raises(sqlite3.IntegrityError):
            with raw_plan_seed(db):
                db.execute("UPDATE plan_nodes SET state='abandoned' WHERE id='node-1'")
    finally:
        db.close()
