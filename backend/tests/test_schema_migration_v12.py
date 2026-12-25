"""Schema v12 adds the provider-attempt settlement access path."""

from __future__ import annotations

import sqlite3


def test_fresh_schema_has_the_ordered_delivery_attempt_index() -> None:
    """A fresh database can seek one attempt in FIFO order."""
    from infra.schema import SCHEMA_SQL, SCHEMA_VERSION

    db = sqlite3.connect(":memory:")
    try:
        db.executescript(SCHEMA_SQL)

        assert SCHEMA_VERSION == 234
        definition = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND name='idx_messages_delivery_attempt'"
        ).fetchone()
        assert definition is not None
        normalized = " ".join(str(definition[0]).lower().split())
        assert "(delivery_attempt_id, input_order)" in normalized
        assert "where delivery_attempt_id is not null" in normalized
    finally:
        db.close()
