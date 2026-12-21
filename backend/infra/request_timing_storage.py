"""Persistence for request timing batches; the timing loop owns scheduling."""
from __future__ import annotations

from typing import TYPE_CHECKING

from infra.analytics_db import cursor_connection as connection

if TYPE_CHECKING:
    from infra.request_timing import Aggregate, SlowRequest


def write_batch(aggregates: dict[tuple[str, str, str, str], Aggregate],
                slow: list[SlowRequest]) -> None:
    """Persist one detached batch in a single DuckDB transaction; raise on failure."""
    values = ", ".join("(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)" for _ in aggregates)
    params = [
        value
        for (day, method, route, status_class), aggregate in aggregates.items()
        for value in (day, method, route, status_class, aggregate.count, aggregate.sum_ms,
                      aggregate.max_ms, aggregate.sum_bytes, aggregate.max_bytes, aggregate.buckets)
    ]
    slow_values = ", ".join("(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)" for _ in slow)
    slow_params = [
        value
        for row in slow
        for value in (row.ts, row.method, row.route, row.status, row.duration_ms,
                      row.dbq_ms, row.db_ms, row.response_bytes, row.dbq_read_ms, row.db_read_ms,
                      row.dbq_bulk_ms, row.db_bulk_ms)
    ]
    with connection() as db:
        cur = db.cursor()
        try:
            cur.sql("BEGIN")
            if aggregates:
                cur.execute(
                    "INSERT INTO request_timing_daily (day, method, route, status_class, count, sum_ms, max_ms, "
                    "sum_bytes, max_bytes, buckets) VALUES " + values + " "
                    "ON CONFLICT (day, method, route, status_class) DO UPDATE SET "
                    "count = request_timing_daily.count + excluded.count, "
                    "sum_ms = request_timing_daily.sum_ms + excluded.sum_ms, "
                    "max_ms = GREATEST(request_timing_daily.max_ms, excluded.max_ms), "
                    "sum_bytes = CASE WHEN request_timing_daily.sum_bytes IS NULL OR excluded.sum_bytes IS NULL "
                    "THEN NULL ELSE request_timing_daily.sum_bytes + excluded.sum_bytes END, "
                    "max_bytes = CASE WHEN request_timing_daily.max_bytes IS NULL OR excluded.max_bytes IS NULL "
                    "THEN NULL ELSE GREATEST(request_timing_daily.max_bytes, excluded.max_bytes) END, "
                    "buckets = list_transform(list_zip(request_timing_daily.buckets, excluded.buckets), "
                    "bucket -> bucket[1] + bucket[2])",
                    params,
                )
            if slow:
                cur.execute(
                    "INSERT INTO request_slow (ts, method, route, status, dur_ms, dbq_ms, db_ms, response_bytes, "
                    "dbq_read_ms, db_read_ms, dbq_bulk_ms, db_bulk_ms) VALUES " + slow_values,
                    slow_params,
                )
            cur.sql("COMMIT")
        finally:
            try:
                cur.close()  # an uncommitted transaction rolls back on close
            finally:
                del cur
