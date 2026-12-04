"""Best-effort, aggregated worker queue wait telemetry.

Call record_worker_wait on the service event loop. Request timing owns the
periodic flush and retention; abrupt termination or a failed write can lose data.
"""
from __future__ import annotations

import logging
import math
from datetime import UTC, datetime

from infra.analytics_db import cursor_connection
from infra.product_events import analytics_disabled
from infra.request_timing import Aggregate, CLIENT_TIMING_RETENTION_DAYS

log = logging.getLogger(__name__)
# "saturated": no slot was free and the caller ran on its existing path instead of waiting.
_OUTCOMES = frozenset({"assigned", "cancelled", "timed_out", "failed", "saturated"})
# Use the request timing diagnostic retention; prune the boundary day nightly.
RETENTION_DAYS = CLIENT_TIMING_RETENTION_DAYS
_pending: dict[tuple[str, str], Aggregate] = {}
flush_failures = 0


def record_worker_wait(wait_seconds: float, outcome: str) -> None:
    """Record one completed wait; this synchronous function must run on the event loop."""
    if outcome not in _OUTCOMES or not math.isfinite(wait_seconds):
        raise ValueError("invalid worker wait outcome or duration")
    if analytics_disabled():
        return
    key = (datetime.now(UTC).date().isoformat(), outcome)
    if key not in _pending:
        _pending[key] = Aggregate()
    _pending[key].add(max(0.0, wait_seconds * 1_000))


def _write_batch(batch: dict[tuple[str, str], Aggregate]) -> None:
    values = ", ".join("(?, ?, ?, ?, ?, ?)" for _ in batch)
    params = [value for (day, outcome), aggregate in batch.items()
              for value in (day, outcome, aggregate.count, aggregate.sum_ms,
                            aggregate.max_ms, aggregate.buckets)]
    _write_prepared(values, params, bool(batch))


def _write_prepared(values: str, params: list, has_rows: bool) -> None:
    with cursor_connection() as db:
        cur = db.cursor()
        try:
            cur.sql("BEGIN TRANSACTION")
            if has_rows:
                cur.execute(
                    "INSERT INTO worker_wait_daily (day, outcome, count, sum_ms, max_ms, buckets) VALUES " + values + " "
                    "ON CONFLICT (day, outcome) DO UPDATE SET "
                    "count = worker_wait_daily.count + excluded.count, "
                    "sum_ms = worker_wait_daily.sum_ms + excluded.sum_ms, "
                    "max_ms = GREATEST(worker_wait_daily.max_ms, excluded.max_ms), "
                    "buckets = list_transform(list_zip(worker_wait_daily.buckets, excluded.buckets), "
                    "bucket -> bucket[1] + bucket[2])", params,
                )
            cur.sql("COMMIT")
        finally:
            try:
                cur.close()
            finally:
                del cur


def _swap_pending() -> dict[tuple[str, str], Aggregate]:
    global _pending
    batch, _pending = _pending, {}
    return batch


def write_pending(batch: dict[tuple[str, str], Aggregate]) -> None:
    """Write one batch off-loop, reporting and dropping failures."""
    global flush_failures
    if not batch:
        return
    try:
        _write_batch(batch)
    except Exception as error:
        flush_failures += 1
        log.warning("worker wait timing flush failed; dropped %d aggregates: %s", len(batch), error)
