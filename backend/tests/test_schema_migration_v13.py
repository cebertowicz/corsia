"""Schema v13 adds the exact active-Turn input access path."""

from __future__ import annotations

import sqlite3


def test_fresh_schema_has_the_ordered_active_turn_index() -> None:
    """A fresh database can seek one Turn's input prefix in FIFO order."""
    from infra.schema import SCHEMA_SQL, SCHEMA_VERSION

    db = sqlite3.connect(":memory:")
    try:
        db.executescript(SCHEMA_SQL)

        assert SCHEMA_VERSION == 234
        definition = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND name='idx_messages_active_turn'"
        ).fetchone()
        assert definition is not None
        normalized = " ".join(str(definition[0]).lower().split())
        assert "(active_turn_id, input_order)" in normalized
        assert "where active_turn_id is not null" in normalized
    finally:
        db.close()
