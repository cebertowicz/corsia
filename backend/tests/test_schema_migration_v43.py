"""Schema v43 adds the frozen checkpoint snapshot columns (#1602)."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _columns(db) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(checkpoints)")}


def test_fresh_schema_has_checkpoint_snapshot_columns():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 237
        assert {"artifact_snapshot_json", "plan_status_snapshot_json"} <= _columns(db)
