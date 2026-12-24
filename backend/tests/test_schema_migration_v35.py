"""Schema v35 adds the cross-source object key to the webhook delivery log."""

from __future__ import annotations

from contextlib import closing
import sqlite3

import pytest

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _has_object_key(db) -> bool:
    columns = {str(row[1]) for row in db.execute("PRAGMA table_info(webhook_deliveries)")}
    indexes = {str(row[1]) for row in db.execute("PRAGMA index_list(webhook_deliveries)")}
    return "object_key" in columns and "idx_webhook_deliveries_object_key" in indexes


def _insert(db, delivery_id: str, object_key: str | None) -> None:
    db.execute(
        "INSERT INTO webhook_deliveries (id,event_type,delivery_id,payload_hash,"
        "status,created_at,object_key) VALUES (?,?,?,?,?,?,?)",
        (delivery_id, "issue_comment", delivery_id, "h", "received", "t", object_key),
    )


def test_fresh_schema_has_unique_object_key():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 232
        assert _has_object_key(db)
        _insert(db, "a", None)
        _insert(db, "b", None)
        _insert(db, "c", "issue_comment:1")
        with pytest.raises(sqlite3.IntegrityError):
            _insert(db, "d", "issue_comment:1")
