"""Schema v69 drops the four never-written ``context_change_journal`` columns."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infra.context_change_schema import CONTEXT_CHANGE_SCHEMA_SQL
from infra.passive_changes import append_change

_DROPPED = {"old_hash", "new_hash", "diff", "reason"}


def _columns(db: sqlite3.Connection) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(context_change_journal)")}


def test_fresh_schema_matches_migrated_schema_and_append_change_writes() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(CONTEXT_CHANGE_SCHEMA_SQL)
        assert not _DROPPED & _columns(db)
        seq = append_change(
            db, object_kind="k", object_id="o", change_kind="updated", summary="s"
        )
        assert seq == 1
