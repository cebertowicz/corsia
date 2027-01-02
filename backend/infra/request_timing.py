"""Non-blocking, aggregate-only HTTP request timing instrumentation.

``response_bytes`` counts body bytes emitted to the client. This middleware
wraps JSON compression, so for gzip-capable clients it records compressed
on-the-wire bytes; the speed gate separately measures TestClient-decoded bytes.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Callable

from infra.analytics_db import cursor_connection as connection
import infra.proc_rusage as proc_rusage
from infra.product_events import analytics_disabled
from infra.request_timing_storage import write_batch

log = logging.getLogger(__name__)

#: Upper edges (ms) of the timing histogram; the browser's copy is STATS_BUCKET_UPPERS in
#: frontend/src/lib/browserPaneStats.ts, tied to this one by a test.
BUCKET_UPPERS = (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1_024, 2_048, 4_096,
                 8_192, 16_384, 32_768, 60_000)
#: Browser-side timing is a diagnostic reading, taken over days; two weeks covers it (see
#: infra/client_request_timing.py), so it is kept for less time than the route timing above.
CLIENT_TIMING_RETENTION_DAYS = 14
_FLUSH_SECONDS = 60
_SLOW_MS = 1_000
#: A request this slow is also logged, so it can be read where the analytics database can't.
_LOGGED_SLOW_MS = 5_000
_UNMATCHED_ROUTE = "<unmatched>"
#: Recorded for a request whose caller gave up first (the handler was cancelled): the client-closed status.
CLIENT_CLOSED = 499
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
#: Every method label a route entry can carry (``_normalized_method``); the browser capture accepts exactly these.
METHOD_LABELS = _HTTP_METHODS | {"OTHER"}


@dataclass
class DbTiming:
    """Mutable request-local database timing totals in milliseconds.

    ``queue_ms`` and ``execution_ms`` total every DB-pool lane, and work on the default
    executor (:func:`infra.db_async.run_off_db`) reaches none of them. The read and
    bulk lanes are also kept apart, so a slow request shows which lane it waited on.
    ``rows_fetched`` and ``cpu_ns`` say what that window was doing instead: rows
    handed back, and the CPU those lanes' threads spent.
    """

    queue_ms: float = 0.0
    execution_ms: float = 0.0
    read_queue_ms: float = 0.0
    read_execution_ms: float = 0.0
    bulk_queue_ms: float = 0.0
    bulk_execution_ms: float = 0.0
    rows_fetched: int = 0
    cpu_ns: int = 0


@dataclass
class Aggregate:
    """One unflushed route/status timing aggregate."""

    count: int = 0
    sum_ms: float = 0.0
    max_ms: float = 0.0
    sum_bytes: int | None = 0
    max_bytes: int | None = 0
    buckets: list[int] = field(default_factory=lambda: [0] * len(BUCKET_UPPERS))

    def add(self, duration_ms: float, response_bytes: int | None = None) -> None:
        """Add one completed request's duration and emitted body length."""
        self.count += 1
        self.sum_ms += duration_ms
        self.max_ms = max(self.max_ms, duration_ms)
        if response_bytes is None:
            self.sum_bytes = None
            self.max_bytes = None
        elif self.sum_bytes is not None:
            self.sum_bytes += response_bytes
            self.max_bytes = max(self.max_bytes or 0, response_bytes)
        for index, upper in enumerate(BUCKET_UPPERS):
            if duration_ms <= upper:
                self.buckets[index] += 1
                return
        self.buckets[-1] += 1


@dataclass(frozen=True)
class SlowRequest:
    """Aggregate-safe details retained only until the next batch flush."""

    ts: datetime
    method: str
    route: str
    status: int
    duration_ms: float
    dbq_ms: float
    db_ms: float
    response_bytes: int | None = None
    dbq_read_ms: float | None = None
    db_read_ms: float | None = None
    dbq_bulk_ms: float | None = None
    db_bulk_ms: float | None = None


_request_db_timing: contextvars.ContextVar[DbTiming | None] = contextvars.ContextVar(
    "request_db_timing", default=None
)
_aggregates: dict[tuple[str, str, str, str], Aggregate] = defaultdict(Aggregate)
_slow_requests: list[SlowRequest] = []
flush_failures = 0


def add_db_timing(queue_seconds: float, execution_seconds: float, lane: str | None = None, rows: int = 0, cpu_ns: int = 0) -> None:
    """Accumulate one database-pool job into the active HTTP request, if any."""
    timing = _request_db_timing.get()
    if timing is None:
        return
    queue_ms = max(0.0, queue_seconds * 1_000)
    execution_ms = max(0.0, execution_seconds * 1_000)
    timing.queue_ms += queue_ms
    timing.execution_ms += execution_ms
    timing.rows_fetched += max(0, rows)
    timing.cpu_ns += max(0, cpu_ns)
    if lane == "read":
        timing.read_queue_ms += queue_ms
        timing.read_execution_ms += execution_ms
    elif lane == "bulk":
        timing.bulk_queue_ms += queue_ms
        timing.bulk_execution_ms += execution_ms


def bucket_percentile(buckets: list[int], percentile: float) -> float:
    """Estimate a percentile from fixed-width log histogram buckets in ms."""
    total = sum(buckets)
    if total == 0:
        return 0.0
    target = total * percentile
    cumulative = 0
    lower = 0.0
    for upper, count in zip(BUCKET_UPPERS, buckets, strict=True):
        if cumulative + count >= target and count:
            fraction = (target - cumulative) / count
            return lower + (upper - lower) * fraction
        cumulative += count
        lower = float(upper)
    return float(BUCKET_UPPERS[-1])


def route_template(scope: dict) -> str:
    """Return the normalized matched route template, never a client path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else _UNMATCHED_ROUTE


def _normalized_method(method: object) -> str:
    """Return one bounded HTTP method label for aggregate keys."""
    method = str(method).upper()
    return method if method in _HTTP_METHODS else "OTHER"


def _route_entry(scope: dict | None) -> str:
    """Return the ``route`` Server-Timing entry naming the matched template, or an empty string.

    The browser reads it from its resource timing entry, so a client-side sample joins the
    server's own aggregate on the same method and template without guessing from a client path.
    """
    if scope is None:
        return ""
    route = route_template(scope)
    if route == _UNMATCHED_ROUTE or '"' in route or "\\" in route:
        return ""
    return f'route;desc="{_normalized_method(scope.get("method"))} {route}", '


def _server_timing(started_at: float, timing: DbTiming, scope: dict | None = None) -> bytes:
    app_ms = (time.perf_counter() - started_at) * 1_000
    return (
        f"{_route_entry(scope)}app;dur={app_ms:.1f}, dbq;dur={timing.queue_ms:.1f}, "
        f"db;dur={timing.execution_ms:.1f}, "
        f"dbq_read;dur={timing.read_queue_ms:.1f}, db_read;dur={timing.read_execution_ms:.1f}, "
        f"dbq_bulk;dur={timing.bulk_queue_ms:.1f}, db_bulk;dur={timing.bulk_execution_ms:.1f}"
    ).encode()


class RequestTimingMiddleware:
    """Measure HTTP completion without buffering response bodies or streams.

    Counts bytes passed to the outer ASGI sender, after JSON compression when
    the client accepts it.
    """

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started_at = time.perf_counter()
        proc_start = proc_rusage.snapshot()  # rendered only if this request is logged as slow
        timing = DbTiming()
        token = _request_db_timing.set(timing)
        status = 500
        response_started = False
        response_bytes = 0
        recorded = False

        async def timed_send(message) -> None:
            nonlocal status, response_started, response_bytes, recorded
            message_type = message["type"]
            if message_type == "http.response.start":
                status = message["status"]
                headers = list(message.get("headers", ()))
                headers.append((b"server-timing", _server_timing(started_at, timing, scope)))
                message = {**message, "headers": headers}
                response_started = True
            elif message_type == "http.response.body":
                response_bytes += len(message.get("body", b""))
                if not message.get("more_body", False) and response_started and not recorded:
                    self._record(scope, started_at, status, timing, response_bytes, proc_start)
                    recorded = True
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        except asyncio.CancelledError:
            # A caller that stops waiting (an in-process call's own time limit) cancels the handler. Unrecorded,
            # the slowest requests would be the ones missing from the route timing.
            if not recorded:
                self._record(scope, started_at, CLIENT_CLOSED, timing, None, proc_start)
            raise
        except Exception:
            # Unhandled errors reach ServerErrorMiddleware outside this one, so
            # its 500 response never passes through timed_send; count it here.
            if not recorded:
                self._record(scope, started_at, status, timing, None, proc_start)
            raise
        finally:
            _request_db_timing.reset(token)

    @staticmethod
    def _record(scope: dict, started_at: float, status: int, timing: DbTiming, response_bytes: int | None = None, proc_start: tuple[int, int] | None = None) -> None:
        duration_ms = (time.perf_counter() - started_at) * 1_000
        route = route_template(scope)
        day = datetime.now(UTC).date().isoformat()
        key = (day, _normalized_method(scope.get("method")), route, f"{status // 100}xx")
        _aggregates[key].add(duration_ms, response_bytes)
        if duration_ms > _SLOW_MS:
            _slow_requests.append(
                SlowRequest(
                    datetime.now(UTC), key[1], route, status, duration_ms,
                    timing.queue_ms, timing.execution_ms, response_bytes,
                    timing.read_queue_ms, timing.read_execution_ms,
                    timing.bulk_queue_ms, timing.bulk_execution_ms,
                )
            )
        if duration_ms > _LOGGED_SLOW_MS:
            # The four figures after response_bytes say what the window was doing. The
            # db_ pair is this request's own: rows its DB jobs handed back, and the CPU
            # those jobs' threads spent. The proc_ pair is the whole process's, sampled
            # over the same window, and is left out where no such counter exists.
            log.warning(
                "slow request %s %s status=%d dur_ms=%.0f dbq_ms=%.0f db_ms=%.0f dbq_read_ms=%.0f "
                "db_read_ms=%.0f dbq_bulk_ms=%.0f db_bulk_ms=%.0f response_bytes=%s "
                "db_rows_fetched=%d db_cpu_ms=%.1f%s",
                key[1], route, status, duration_ms, timing.queue_ms, timing.execution_ms,
                timing.read_queue_ms, timing.read_execution_ms, timing.bulk_queue_ms,
                timing.bulk_execution_ms, response_bytes, timing.rows_fetched,
                timing.cpu_ns / 1e6, proc_rusage.format_window(proc_start),
            )


_Batch = tuple[dict[tuple[str, str, str, str], Aggregate], list[SlowRequest]]


def _swap_pending() -> _Batch:
    """Detach the pending batch; called only on the event-loop thread."""
    global _aggregates, _slow_requests
    batch = (_aggregates, _slow_requests)
    _aggregates = defaultdict(Aggregate)
    _slow_requests = []
    return batch


_active_flush: asyncio.Task | None = None


def _write_timing_batches(aggregates, slow, waits) -> None:
    global flush_failures
    from infra import worker_wait_timing

    if aggregates or slow:
        try:
            write_batch(aggregates, slow)
        except Exception as error:
            flush_failures += 1
            log.warning("request timing flush failed; dropped %d aggregate keys and %d slow rows: %s",
                        len(aggregates), len(slow), error)
    worker_wait_timing.write_pending(waits)


async def flush_pending() -> None:
    """Flush both timing batches off-loop, joining an earlier in-flight write."""
    global _active_flush
    from infra import worker_wait_timing

    while _active_flush is not None:
        await asyncio.shield(_active_flush)
        if _active_flush is not None and _active_flush.done():
            _active_flush = None
    aggregates, slow = _swap_pending()
    waits = worker_wait_timing._swap_pending()
    if analytics_disabled() or not (aggregates or slow or waits):
        return

    task = _active_flush = asyncio.create_task(
        asyncio.to_thread(_write_timing_batches, aggregates, slow, waits)
    )
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise
    finally:
        if _active_flush is task and task.done():
            _active_flush = None


async def _flush_loop() -> None:
    """Flush timing aggregates at a bounded cadence until lifespan shutdown."""
    try:
        while True:
            await asyncio.sleep(_FLUSH_SECONDS)
            await flush_pending()
    except asyncio.CancelledError:
        await flush_pending()
        raise


def start_flush_loop() -> asyncio.Task:
    """Start the single lifespan-owned timing flush task."""
    return asyncio.create_task(_flush_loop(), name="request-timing-flush")


def window_start(days: int) -> date:
    """Return the first UTC day of an inclusive window: today and days-1 before it."""
    return datetime.now(UTC).date() - timedelta(days=days - 1)


def query_route_timing(conn, days: int) -> list[tuple]:
    """Return route timing rows for the inclusive UTC day window."""
    return conn.execute(
        "SELECT day, method, route, status_class, count, max_ms, buckets, sum_bytes, max_bytes, sum_ms "
        "FROM request_timing_daily WHERE day >= ?", (window_start(days),),
    ).fetchall()


def prune_retention(now: datetime | None = None) -> None:
    """Prune timing analytics retention windows during the existing nightly job."""
    if analytics_disabled():
        return
    now = now or datetime.now(UTC)
    try:
        from infra.worker_wait_timing import RETENTION_DAYS

        statements = (
            ("DELETE FROM request_slow WHERE ts < ?", now - timedelta(days=30)),
            ("DELETE FROM request_timing_daily WHERE day < ?", (now - timedelta(days=90)).date()),
            ("DELETE FROM client_request_timing_daily WHERE day < ?",
             (now - timedelta(days=CLIENT_TIMING_RETENTION_DAYS)).date()),
            ("DELETE FROM worker_wait_daily WHERE day < ?", (now - timedelta(days=RETENTION_DAYS)).date()),
        )
        for sql, cutoff in statements:
            with connection() as db:
                cur = db.cursor()
                try:
                    cur.execute(sql, (cutoff,))
                finally:
                    try:
                        cur.close()
                    finally:
                        del cur
    except Exception:
        log.exception("request timing analytics retention failed")


def _reset_for_tests() -> None:
    """Clear process-local timing state between tests."""
    global flush_failures
    _swap_pending()
    flush_failures = 0
