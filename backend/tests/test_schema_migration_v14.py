"""Schema v14 gives each retained Turn a durable pending-usage handoff."""

from __future__ import annotations

import sqlite3


def test_fresh_schema_has_turn_owned_pending_usage_receipts() -> None:
    from infra.schema import SCHEMA_SQL, SCHEMA_VERSION

    db = sqlite3.connect(":memory:")
    try:
        db.executescript(SCHEMA_SQL)

        assert SCHEMA_VERSION == 236
        column = next(
            row for row in db.execute("PRAGMA table_info(active_turns)")
            if row[1] == "usage_receipts_json"
        )
        assert column[3] == 1
        assert column[4] == "'{}'"
        definition = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND name='idx_active_turns_pending_usage'"
        ).fetchone()
        assert definition is not None
        normalized = " ".join(str(definition[0]).lower().split())
        assert "where usage_receipts_json <> '{}'" in normalized
    finally:
        db.close()
