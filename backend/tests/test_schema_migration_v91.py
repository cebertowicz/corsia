"""Schema 91 adds nullable author-declared plan-node size."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infra.database import initialize_schema
from infra.migration_90_to_91_plan_node_size import migrate_90_to_91
from plans import service
from tests.plan_writer_authorizer import raw_plan_seed
from tests.v041_database import fresh_database, upgraded_v041


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_a_task_size_is_optional_and_checked(build):
    insert = (
        "INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,acceptance_criteria,commitment_id,created_at,updated_at,size) "
        "VALUES (?,'p',0,'task','T','Done',?,'t','t',?)"
    )
    with closing(build()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        with raw_plan_seed(db):
            db.execute("INSERT INTO plans (id,owner_kind,owner_id,created_at,updated_at) VALUES ('p','thread','o','t','t')")
            db.execute(insert, ("sized", "sized", "XL"))
            db.execute(insert, ("unsized", "unsized", None))
        with pytest.raises(sqlite3.IntegrityError, match="size"):
            with raw_plan_seed(db):
                db.execute(insert, ("invalid", "invalid", "huge"))


def test_pre_v51_node_creation_refuses_size_and_workflow_fields():
    """A migration running the plan service before v51 has no workflow or size columns."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        db.execute("DROP INDEX idx_plan_nodes_workflow_ref")
        for column in ("size", "workflow_ref", "workflow_version", "workflow_step", "difficulty"):
            db.execute(f"ALTER TABLE plan_nodes DROP COLUMN {column}")
        db.commit()

        plan = service.ensure_plan("thread", "migration", db=db)
        with pytest.raises(service.PlanInputError, match="size requires schema version 91"):
            service.add_node(
                plan.id, kind="task", title="Reject size",
                acceptance_criteria="Must require schema 91", size="M", db=db,
            )
        with pytest.raises(service.PlanInputError, match="workflow fields require schema version 51"):
            service.add_node(
                plan.id, kind="task", title="Reject workflow",
                acceptance_criteria="Must require schema 51", workflow_ref="x", db=db,
            )
