"""Schema v45 records the check suite of check-suite deliveries."""

from __future__ import annotations


from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION
from infra.webhook_delivery_log import LAST_WITHOUT_ID_SQL


def _has_check_suite_id(db) -> bool:
    columns = {str(row[1]) for row in db.execute("PRAGMA table_info(webhook_deliveries)")}
    indexes = {str(row[1]) for row in db.execute("PRAGMA index_list(webhook_deliveries)")}
    return "check_suite_id" in columns and "idx_webhook_deliveries_check_suite" in indexes


def test_fresh_schema_has_check_suite_id():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert SCHEMA_VERSION == 233
        assert _has_check_suite_id(db)


def test_receipt_lookups_use_the_indexes():
    """The sweep's two log reads stay bounded as the log grows (EAS21)."""
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        per_suite = " ".join(str(row[-1]) for row in db.execute(
            "EXPLAIN QUERY PLAN SELECT check_suite_id, MIN(created_at) FROM webhook_deliveries "
            "WHERE event_type='check_suite' AND action='completed' "
            "AND ((check_suite_id=? AND created_at>=?)) GROUP BY check_suite_id", (1, "t"),
        ))
        since = " ".join(str(row[-1]) for row in db.execute(
            f"EXPLAIN QUERY PLAN {LAST_WITHOUT_ID_SQL}",
        ))
    assert "idx_webhook_deliveries_check_suite" in per_suite
    assert "idx_webhook_deliveries_event" in since and "TEMP B-TREE" not in since
    assert "SCAN webhook_deliveries" not in since, "never a full-table scan"
