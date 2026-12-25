"""Schema v42 adds what each user has seen of a thread's plan in the pane."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION

# The table as the current schema leaves it; v49 dropped ``folded_through``.
_COLUMNS = {"user_id", "thread_id", "seen_through", "updated_at"}


def _columns(db) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(plan_pane_views)")}


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 233


def test_fresh_schema_creates_the_pane_view_table():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert _columns(db) == _COLUMNS
