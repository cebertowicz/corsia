"""Schema v106 adds the stored plan aggregates and proves them against a recount (#731)."""

from __future__ import annotations

import sqlite3


from infra.plan_aggregates_schema import (
    NODE_AGGREGATE_COLUMNS, NODE_AGGREGATE_INDEXES, NODE_AGGREGATE_NAMES,
    PLAN_AGGREGATE_COLUMNS, PRE_AGGREGATE_NODE_COLUMNS,
)
from infra.schema import SCHEMA_SQL
from plans import service
from tests.v041_database import upgraded_v041


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA_SQL)
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at)"
        " VALUES ('owner','user','p','Owner','t','t')"
    )
    db.commit()
    return db


def _task(db, plan_id: str, title: str, **kwargs):
    kind = kwargs.pop("kind", "task")
    return service.add_node(
        plan_id, kind=kind, title=title, acceptance_criteria="done", db=db, **kwargs,
    )


def _columns(db, table: str) -> dict[str, tuple]:
    return {
        row["name"]: (row["type"], row["notnull"], row["dflt_value"], row["pk"])
        for row in db.execute(f"PRAGMA table_info({table})")
    }


def _objects(db, table: str) -> dict[str, str]:
    return {
        row["name"]: " ".join(row["sql"].split()) for row in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger')"
            " AND sql IS NOT NULL", (table,),
        )
    }


def test_a_migrated_database_has_the_shape_of_a_fresh_one() -> None:
    db = upgraded_v041()
    fresh = _fresh()
    assert "sub_open" in _columns(db, "plan_nodes")
    for table in ("plan_nodes", "plans"):
        assert _columns(db, table) == _columns(fresh, table), table
        assert _objects(db, table) == _objects(fresh, table), table


def test_every_node_column_is_either_before_the_aggregates_or_one_of_them() -> None:
    columns = {row["name"] for row in _fresh().execute("PRAGMA table_info(plan_nodes)")}
    before = set(PRE_AGGREGATE_NODE_COLUMNS)
    assert not before & NODE_AGGREGATE_NAMES
    assert columns == before | NODE_AGGREGATE_NAMES, columns ^ (before | NODE_AGGREGATE_NAMES)
    assert {name for name, _ in NODE_AGGREGATE_COLUMNS} == NODE_AGGREGATE_NAMES
    assert len(NODE_AGGREGATE_INDEXES) == 6
    assert len(PLAN_AGGREGATE_COLUMNS) == 10


def test_a_plan_write_after_the_migration_still_bumps_the_plan_but_the_hook_does_not() -> None:
    db = upgraded_v041()
    plan = service.ensure_plan("thread", "thread-2", db=db)
    phase = _task(db, plan.id, "Phase", kind="phase")
    task = _task(db, plan.id, "open", parent_id=phase.id)
    db.commit()

    def revision() -> int:
        return db.execute("SELECT revision FROM plans WHERE id=?", (plan.id,)).fetchone()[0]

    before = revision()
    service.transition_node(task.id, "active", db=db)

    # One node write, one plan bump; the aggregate UPDATEs on the ancestors added none.
    assert revision() == before + 1
