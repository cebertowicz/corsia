"""Schema v29 adds the per-Turn unattributed-dispatch measurement table."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 232


def test_fresh_schema_creates_the_measurement_table():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        columns = {
            row[1]
            for row in db.execute("PRAGMA table_info(plan_unattributed_dispatches)")
        }
        assert columns == {
            "turn_id", "thread_id", "call_count", "plan_state", "created_at",
        }
