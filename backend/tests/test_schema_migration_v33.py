"""Schema v33 adds provider-reset identity to the existing liveness row."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


_RESET_COLUMNS = {"provider_reset_at", "provider_reset_turn_id"}


def _columns(db) -> set[str]:
    return {
        str(row[1])
        for row in db.execute("PRAGMA table_info(plan_liveness_wakes)")
    }


def test_fresh_schema_has_provider_reset_columns():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 231
        assert _RESET_COLUMNS <= _columns(db)
