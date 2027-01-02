"""Async bridge for SQLite DB work."""

from __future__ import annotations

import asyncio
import contextvars
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from loguru import logger

from infra import cpu_sampler
from infra.db_connection import job_cursors, mark_pool_worker

def _lane_workers(default: int) -> int:
    """Worker threads for one lane: ``default``, or the measurement override when it is set.

    ``CORSIA_DB_POOL_WORKERS`` exists only so the read-cost speed gate (``scripts/speed_gate``) can serve a
    request from the same pooled connection on every run; it is not an operator tuning knob and nothing
    else reads it. Unset or empty, every lane keeps its own default. This is the only place it is read.
    """
    override = os.environ.get("CORSIA_DB_POOL_WORKERS", "").strip()
    return int(override) if override else default


_pool = ThreadPoolExecutor(max_workers=_lane_workers(8), thread_name_prefix="db", initializer=mark_pool_worker)
# Read-only lanes, so a page read never queues behind writes or report scans on
# the default pool, and a report scan holds at most its own lane's threads.
_read_pool = ThreadPoolExecutor(
    max_workers=_lane_workers(6), thread_name_prefix="db-read", initializer=mark_pool_worker, initargs=("read",),
)
_bulk_pool = ThreadPoolExecutor(
    max_workers=_lane_workers(2), thread_name_prefix="db-bulk", initializer=mark_pool_worker, initargs=("bulk",),
)
_admission = threading.Condition()
_active_jobs = 0
_pool_closing = False


@dataclass
class _TimedResult:
    """One DB job's wall window, the rows it read and the CPU its thread spent.

    ``cpu_ns`` is thread CPU, so a job that spent its window waiting on a lock or
    the disk reports almost none of it: the two together tell a slow read from a
    slow wait.
    """

    value: object
    started_at: float
    finished_at: float
    rows: int = 0
    cpu_ns: int = 0


def _run_db_job(fn, scope: str, rows: list[int] | None = None):
    from infra.database import db_job_boundary

    global _active_jobs
    with _admission:
        while _pool_closing:
            _admission.wait()
        _active_jobs += 1
    try:
        with db_job_boundary(scope), job_cursors(scope, rows):
            return fn()
    finally:
        with _admission:
            _active_jobs -= 1
            _admission.notify_all()


def _run_timed_db_job(fn, scope: str, pool: str) -> _TimedResult:
    """Run one database job while measuring only the worker execution window.

    ``pool`` names the executor the job was sent to, for the CPU sampler's per-pool totals.
    """
    rows = [0]
    started_at = time.perf_counter()
    cpu_started = time.thread_time_ns()
    sampler = cpu_sampler._sampler
    try:
        value = _run_db_job(fn, scope, rows)
    except BaseException as error:
        # One measurement serves both readers: the job's own figure and the
        # sampler's per-pool total. The rows and CPU the job reached are still what
        # its window did, and this is the only place they can be read: the counter
        # goes out of scope with the job.
        cpu_ns = time.thread_time_ns() - cpu_started
        if sampler is not None:
            sampler.record_job_cpu(pool, cpu_sampler._callable_name(fn), cpu_ns)
        error._corsia_db_timing = (  # type: ignore[attr-defined]  # the carrier _run_shielded reads back
            started_at, time.perf_counter(), rows[0], cpu_ns,
        )
        raise
    cpu_ns = time.thread_time_ns() - cpu_started
    if sampler is not None:
        sampler.record_job_cpu(pool, cpu_sampler._callable_name(fn), cpu_ns)
    return _TimedResult(value, started_at, time.perf_counter(), rows[0], cpu_ns)


async def run_in_db(fn, *args, **kwargs):
    """Run a sync SQLite job on the DB pool; see :func:`_run_shielded`."""
    return await _run_shielded(_pool, None, fn, *args, **kwargs)


async def run_read(fn, *args, **kwargs):
    """Run a short page read on the read lane, whose connections are ``query_only``.

    Only for a job that never writes, end to end: any write there raises.
    """
    return await _run_shielded(_read_pool, "read", fn, *args, **kwargs)


async def run_bulk(fn, *args, **kwargs):
    """Run a long report scan on the bulk lane, which may write TEMP tables but never the main database."""
    return await _run_shielded(_bulk_pool, "bulk", fn, *args, **kwargs)


def bulk_worker_count() -> int:
    """Return the configured size of the bulk read lane."""
    return _bulk_pool._max_workers


@asynccontextmanager
async def use_db_context(context, /):
    """Enter and exit one sync context manager on the DB pool, off the event loop.

    A ``with`` body whose manager opens or closes a SQLite write transaction cannot
    stay on the loop, and lifting the whole body into a worker function is not
    always possible. ``with`` treats a failed ``__enter__`` as no exit to run, so a
    failed enter calls no ``__exit__`` either. A caller cancelled while the enter job
    runs still waits for it (``_run_shielded``); if it entered, it is exited with that
    cancellation before it propagates. The caller's in-flight exception is read here,
    on the loop, before the exit job is submitted; a true exit result suppresses it
    and a failure inside the manager's own exit replaces it, as an inline ``with`` does.
    Enter and exit each run in their own copy of the caller's context, so the manager
    must not set a context variable in one and reset it in the other.
    """
    entered = []

    def enter():
        value = context.__enter__()
        entered.append(True)
        return value

    try:
        value = await run_in_db(enter)
    except asyncio.CancelledError:
        if entered:
            await run_in_db(context.__exit__, *sys.exc_info())
        raise
    try:
        yield value
    except BaseException:
        if not await run_in_db(context.__exit__, *sys.exc_info()):
            raise
    else:
        await run_in_db(context.__exit__, None, None, None)


async def run_in_db_unless_owned(owned_db, fn, /, *args, **kwargs):
    """Run a sync SQLite job on the DB pool, or inline when the caller passed the connection it owns.

    A caller-owned connection belongs to the caller's thread and transaction and cannot move to
    a pool thread, so only ``db=None`` (production) leaves the event loop.
    """
    if owned_db is not None:
        return fn(*args, **kwargs)
    return await run_in_db(fn, *args, **kwargs)


async def run_off_db(fn, *args, **kwargs):
    """Run a sync job that also waits on something slower than SQLite (a guidance save's Git lock
    and sweep) with the same contract, in the default executor so the wait holds no DB worker."""
    return await _run_shielded(None, None, fn, *args, **kwargs)


def _in_callers_context():
    """The call that runs a job in a copy of this caller's context, as ``asyncio.to_thread`` does.

    A free-threaded build starts each thread with a copy of its starter's context, and a pool
    keeps its threads: without this a job would read the task-local ids of whichever caller
    first started its worker.
    """
    return contextvars.copy_context().run


async def _run_shielded(executor, lane, fn, /, *args, **kwargs):
    """Run a sync function and never outlive its caller after cancellation.

    ``run_in_executor`` cancellation only cancels the asyncio wrapper; a worker
    already executing SQLite code continues in the thread pool. Letting the
    awaiting task report cancellation before that exact worker finishes breaks
    shutdown/restart isolation: the old process can mutate newly recovered
    delivery state after its task registry is empty. Shield the worker future,
    join it on cancellation, consume its result, then propagate cancellation.

    On the read-only lanes a job still waiting in the queue when its caller is
    cancelled is dropped instead: it has touched nothing, its result has no
    reader, and running it would only hold a lane worker that later reads queue
    behind. A job that writes always runs once queued, as before.

    Only a DB-pool job reaches the request's database figures. The default executor
    (:func:`run_off_db`) runs shell, Git and filesystem work, so its window is no
    database number, however long it is. A cancelled caller's job counts too, once it
    has been joined: without it, the slowest requests would be the ones whose time
    can't be explained. A dropped job counts the wait it had.
    """
    loop = asyncio.get_running_loop()
    scope = getattr(fn, "__qualname__", type(fn).__name__)
    if args or kwargs:
        fn = partial(fn, *args, **kwargs)
    # The default executor (run_off_db) is not a DB pool: its CPU is counted apart from "db",
    # and its wall time is booked into no database figure either.
    off_db = executor is None
    pool = f"db-{lane}" if lane else ("off-db" if off_db else "db")
    submitted_at = time.perf_counter()

    def book(started_at: float, finished_at: float, rows: int, cpu_ns: int) -> None:
        if not off_db:
            from infra.request_timing import add_db_timing

            add_db_timing(started_at - submitted_at, finished_at - started_at, lane, rows, cpu_ns)

    queued = None
    if lane is None:
        future = loop.run_in_executor(executor, _in_callers_context(), _run_timed_db_job, fn, scope, pool)
    else:
        # What run_in_executor does, keeping the pool's future so an unstarted job can be withdrawn.
        queued = executor.submit(_in_callers_context(), _run_timed_db_job, fn, scope, pool)
        future = asyncio.wrap_future(queued, loop=loop)
    try:
        timed = await asyncio.shield(future)
        book(timed.started_at, timed.finished_at, timed.rows, timed.cpu_ns)
        return timed.value
    except BaseException as error:
        if not isinstance(error, asyncio.CancelledError):
            if timing := getattr(error, "_corsia_db_timing", None):
                book(*timing)
            raise
        # Every cancellation is booked below, after the join, and nowhere else.
        cancelled = error
        withdrawn_at = None
        if queued is not None and queued.cancel():  # succeeds only if no worker has started it
            withdrawn_at = time.perf_counter()
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                # Repeated cancellation still cannot let the executor worker
                # escape the lifetime of the task that submitted it.
                continue
            except GeneratorExit:  # discarded, not cancelled: callers must see which, to await nothing
                raise
            except BaseException:
                # The caller's cancellation remains authoritative once the
                # exact worker has finished, even if that worker also failed.
                break
        _book_cancelled(book, future, withdrawn_at)
        raise cancelled


def _book_cancelled(book, future, withdrawn_at: float | None) -> None:
    """Book the settled job of a cancelled caller: its window if it ran, only its wait if it was withdrawn.

    Never raises: a figure is not worth replacing the caller's cancellation.
    """
    # Reading the failure also consumes it, so it cannot surface later as an
    # unobserved future exception.
    failure = None if future.cancelled() else future.exception()
    try:
        if withdrawn_at is not None:
            book(withdrawn_at, withdrawn_at, 0, 0)
        elif failure is not None:
            if timing := getattr(failure, "_corsia_db_timing", None):
                book(*timing)
        elif not future.cancelled():
            timed = future.result()
            book(timed.started_at, timed.finished_at, timed.rows, timed.cpu_ns)
    except Exception as error:
        logger.warning("db_async: could not record a cancelled job's timing: {}", error)


def close_pool(close, timeout: float = 10.0) -> None:
    """Close pooled connections without admitting a DB job across that boundary.

    A queue barrier alone is racy: a job submitted after its barrier can start
    while the caller closes a connection. Holding admission until ``close``
    finishes makes pool replacement and shutdown one atomic ownership change.
    """
    global _pool_closing
    with _admission:
        while _pool_closing:
            _admission.wait()
        _pool_closing = True
        if not _admission.wait_for(lambda: _active_jobs == 0, timeout=timeout):
            _pool_closing = False
            _admission.notify_all()
            raise TimeoutError("DB jobs did not drain before pool close")
    try:
        close()
    finally:
        with _admission:
            _pool_closing = False
            _admission.notify_all()


def shutdown():
    """Shut down the DB thread pool and its read and bulk lanes."""
    logger.info("db_async: shutting down thread pool (3s timeout)")

    done = threading.Event()

    def _do_shutdown():
        pools = (_pool, _read_pool, _bulk_pool)
        for pool in pools:  # cancel every lane's queue before waiting on any of them
            pool.shutdown(wait=False, cancel_futures=True)
        for pool in pools:
            pool.shutdown(wait=True)
        done.set()

    t = threading.Thread(target=_do_shutdown, daemon=True)
    t.start()

    if not done.wait(timeout=3.0):
        logger.warning(
            "db_async: pool shutdown timed out after 3s — proceeding with exit"
        )
    else:
        logger.info("db_async: thread pool shut down cleanly")
