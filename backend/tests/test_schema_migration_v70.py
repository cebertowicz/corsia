"""Schema v70 removes the index used only by reply-window projection."""

from __future__ import annotations

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION

_INDEX = "idx_messages_unbound_human_turn"


def _has_index(db: sqlite3.Connection) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (_INDEX,)
    ).fetchone() is not None


def test_fresh_schema_does_not_create_the_removed_index() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)

        assert SCHEMA_VERSION >= 70
        assert not _has_index(db)
