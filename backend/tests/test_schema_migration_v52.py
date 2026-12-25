"""Schema v52 adds nullable workflow task fields without backfill."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


_WORKFLOW_COLUMNS = {"workflow_ref", "workflow_version", "workflow_step", "difficulty"}


def test_fresh_schema_has_nullable_workflow_fields():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        details = {
            str(row[1]): row for row in db.execute("PRAGMA table_info(plan_nodes)")
        }

    assert SCHEMA_VERSION == 233
    assert _WORKFLOW_COLUMNS <= set(details)
    assert all(details[name][3] == 0 for name in _WORKFLOW_COLUMNS)
