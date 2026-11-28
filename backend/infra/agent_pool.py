"""Parent-owned, bounded subprocess pool."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import sys
import time
import uuid

from automation.continuation.cadence import CONTINUATION_SWEEP_INTERVAL
from infra.agent_pool_child import MAX_FRAME, OPERATIONS
from infra.agent_pool_diagnostics import capture_stderr, worker_error_detail
from infra.agent_pool_worker import (  # noqa: F401 (the pool's errors are re-exported here)
    PoolClosed, PoolError, PoolSaturated, Worker, WorkerFailed, WorkerState, worker_environment as _environment,
)
from infra.process_termination import CANCEL_GRACE_SECONDS, terminate_children


def core_ceiling() -> int:
    # Approved on-demand pool sizing: two workers on eight cores, at most six
    # on 32 cores (design suggestion 42cda07d).
    return max(1, min(6, (os.cpu_count() or 1) // 4))


def _encode(value: dict) -> bytes:
    try:
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError) as exc:
        raise ValueError("payload must be JSON") from exc
    if not data or len(data) > MAX_FRAME:
        raise ValueError("invalid frame size")
    return struct.pack("!I", len(data)) + data


async def _read_frame(stream: asyncio.StreamReader) -> dict:
    try:
        size = struct.unpack("!I", await stream.readexactly(4))[0]
        if not 0 < size <= MAX_FRAME:
            raise WorkerFailed("invalid worker frame size")
        result = json.loads(await stream.readexactly(size))
        if not isinstance(result, dict):
            raise WorkerFailed("invalid worker frame")
        return result
    except (asyncio.IncompleteReadError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkerFailed("worker exited or sent malformed frame") from exc


class AgentPool:
    # Two sweep intervals retain a child across a light continuation sweep.
    # Reuse the installer's TERM-to-KILL grace for child termination.
    def __init__(self, *, limit: int | None = None, idle_seconds: float = 2 * CONTINUATION_SWEEP_INTERVAL, cancel_grace: float = CANCEL_GRACE_SECONDS):
        ceiling = core_ceiling()
        if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= ceiling):
            raise ValueError("limit exceeds core ceiling")
        if idle_seconds <= 0 or cancel_grace < 0:
            raise ValueError("invalid lifecycle duration")
        self.limit = limit or ceiling
        self.idle_seconds = idle_seconds
        self.cancel_grace = cancel_grace
        self._condition = asyncio.Condition()
        self._workers: dict[asyncio.subprocess.Process, Worker] = {}
        self._pending_cleanup: set[asyncio.Task] = set()
        self._reserved = 0
        self._waiting = 0  # callers parked for a slot; a caller that won't wait never takes one ahead of them
        self._closed = False

    def _register(self, proc) -> Worker:
        worker = Worker(proc)
        self._workers[proc] = worker
        worker.stderr = asyncio.create_task(capture_stderr(worker))
        return worker

    async def _acquire(self, *, wait_for_slot=True):
        async with self._condition:
            while True:
                if self._closed:
                    raise PoolClosed("pool closed")
                if not wait_for_slot and self._waiting:
                    raise PoolSaturated("a waiting caller is ahead")
                for worker in list(self._workers.values()):
                    if worker.state is WorkerState.IDLE:
                        worker.timer.cancel()
                        worker.timer = None
                        if worker.proc.returncode is None:
                            worker.state = WorkerState.BUSY
                            return worker
                        worker.state = WorkerState.REAPING
                        self._track_cleanup(self._discard(worker), reported=True)
                if len(self._workers) + self._reserved < self.limit:
                    self._reserved += 1
                    break
                if not wait_for_slot:
                    raise PoolSaturated("no free worker slot")
                self._waiting += 1
                try:
                    await self._condition.wait()
                finally:
                    self._waiting -= 1
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            sys.executable, "-m", "infra.agent_pool_child", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_environment(),
        ))
        try:
            proc = await asyncio.shield(spawn)
        except OSError as exc:
            async with self._condition:
                self._reserved -= 1
                self._condition.notify_all()
            raise WorkerFailed(f"worker spawn failed: {exc}") from exc
        except BaseException:
            await self._wait_cleanup(self._finish_abandoned_spawn(spawn))
            raise
        self._reserved -= 1
        worker = self._register(proc)
        try:
            async with self._condition:
                self._condition.notify_all()
            if self._closed:
                raise PoolClosed("pool closed")
            ready = await self._run_io(worker, _read_frame(proc.stdout))
            if set(ready) != {"version", "type", "priority"} or ready["version"] != 1 or ready["type"] != "ready" or ready["priority"] not in ("lowered", "permission_denied", "failed"):
                raise WorkerFailed("invalid worker readiness frame")
            if ready["priority"] != "lowered":
                logging.getLogger(__name__).warning("Could not lower worker priority: %s", ready["priority"])
            if self._closed:
                raise PoolClosed("pool closed")
            worker.state = WorkerState.BUSY
            return worker
        except asyncio.CancelledError as exc:
            await self._wait_cleanup(self._discard(worker))
            task = asyncio.current_task()
            if self._closed and task is not None and not task.cancelling():
                raise PoolClosed("pool closed during startup") from exc
            raise
        except WorkerFailed as exc:
            await self._wait_cleanup(self._discard(worker))
            detail = await worker_error_detail(worker)
            raise WorkerFailed(f"{exc}: {detail}" if detail else str(exc)) from exc
        except BaseException:
            await self._wait_cleanup(self._discard(worker))
            raise

    def _track_cleanup(self, coro, *, reported=False):
        task = asyncio.create_task(coro)
        self._pending_cleanup.add(task)
        def finished(done):
            self._pending_cleanup.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None and not reported:
                logging.getLogger(__name__).error("Worker cleanup failed: %s", type(error).__name__)
        task.add_done_callback(finished)

    async def _wait_cleanup(self, coro):
        """Keep cleanup owned even if the caller is cancelled again while reaping."""
        task = asyncio.create_task(coro)
        interrupted = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                interrupted = True
        result = task.result()
        if interrupted:
            raise asyncio.CancelledError
        return result

    async def _finish_abandoned_spawn(self, spawn):
        try:
            proc = await spawn
            worker = self._register(proc)
            try:
                await self._discard(worker)
            except Exception:
                # Only the reaper's recorded failure is handled here.
                if worker.state is not WorkerState.REAP_FAILED:
                    raise
        finally:
            async with self._condition:
                self._reserved -= 1
                self._condition.notify_all()

    async def _run_io(self, worker, operation):
        if self._closed:
            operation.close()
            raise WorkerFailed("pool closed during call")
        worker.io = asyncio.create_task(operation)
        try:
            return await worker.io
        finally:
            worker.io = None

    async def _discard(self, worker):
        if worker.proc not in self._workers:
            return
        if worker.reaper is None:
            worker.state = WorkerState.REAPING
            worker.reaper = asyncio.create_task(self._reap(worker))
            def finished(done):
                worker.reaper = None
                if not done.cancelled() and (error := done.exception()) is not None:
                    worker.state = WorkerState.REAP_FAILED
                    logging.getLogger(__name__).error("Worker reap failed: %s", type(error).__name__)
            worker.reaper.add_done_callback(finished)
        await asyncio.shield(worker.reaper)

    async def _expire_idle(self, worker):
        try:
            await asyncio.sleep(self.idle_seconds)
            async with self._condition:
                if worker.state is not WorkerState.IDLE:
                    return
                worker.timer = None
                worker.state = WorkerState.REAPING
            await self._discard(worker)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Only the reaper's recorded failure is handled here.
            if worker.state is not WorkerState.REAP_FAILED:
                raise

    async def _reap(self, worker):
        proc = worker.proc
        if worker.io is not None:
            worker.io.cancel()
            await asyncio.gather(worker.io, return_exceptions=True)
        if proc.returncode is None and not self._closed:
            try:
                proc.stdin.write(_encode({"version": 1, "type": "cancel"}))
                await asyncio.wait_for(proc.stdin.drain(), self.cancel_grace)
            except (BrokenPipeError, ConnectionError, asyncio.TimeoutError):
                pass
        if not proc.stdin.is_closing():
            proc.stdin.transport.abort()
        async def drain_output():
            while await proc.stdout.read(65536):
                pass
        drainer = asyncio.create_task(drain_output())
        try:
            if proc.returncode is None and not self._closed:
                try:
                    await asyncio.wait_for(proc.wait(), self.cancel_grace)
                except asyncio.TimeoutError:
                    pass
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), self.cancel_grace)
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
            await proc.wait()
            await drainer
            await asyncio.shield(worker.stderr)
            try:
                await proc.stdin.wait_closed()
            except (BrokenPipeError, ConnectionError):
                pass
        finally:
            if not drainer.done():
                drainer.cancel()
                await asyncio.gather(drainer, return_exceptions=True)
        async with self._condition:
            self._workers.pop(proc, None)
            self._condition.notify_all()

    async def call(self, operation: str, payload, *, agent_id: str, thread_id: str,
                   queue_timeout: float, execution_timeout: float, wait_for_slot: bool = True):
        if operation not in OPERATIONS:
            raise ValueError("unknown operation")
        if not all(isinstance(v, str) and v for v in (agent_id, thread_id)):
            raise ValueError("identity required")
        if any(value is not None and value <= 0 for value in (queue_timeout, execution_timeout)):
            raise ValueError("deadlines must be positive or None")
        identity = {"call_id": uuid.uuid4().hex, "agent_id": agent_id, "thread_id": thread_id}
        frame = _encode({"version": 1, "type": "call", "identity": identity, "operation": operation, "payload": payload})
        from infra.worker_wait_timing import record_worker_wait
        started = time.monotonic()
        try:
            async with asyncio.timeout(queue_timeout):
                worker = await self._acquire(wait_for_slot=wait_for_slot)
        except asyncio.CancelledError:
            record_worker_wait(time.monotonic() - started, "cancelled")
            raise
        except asyncio.TimeoutError:
            record_worker_wait(time.monotonic() - started, "timed_out")
            raise
        except BaseException as exc:
            record_worker_wait(time.monotonic() - started, "saturated" if isinstance(exc, PoolSaturated) else "failed")
            raise
        queue_seconds = time.monotonic() - started
        record_worker_wait(queue_seconds, "assigned")
        execution_started = time.monotonic()
        proc = worker.proc
        reusable = False
        try:
            async def exchange():
                proc.stdin.write(frame)
                await proc.stdin.drain()
                result = await _read_frame(proc.stdout)
                if result.get("version") != 1 or result.get("type") != "result" or result.get("identity") != identity or "payload" not in result:
                    raise WorkerFailed("invalid worker response")
                return result["payload"]
            value = await asyncio.wait_for(self._run_io(worker, exchange()), execution_timeout)
            reusable = True
            return value
        except (WorkerFailed, BrokenPipeError, ConnectionError) as exc:
            await self._wait_cleanup(self._discard(worker))
            detail = await worker_error_detail(worker)
            raise WorkerFailed(f"{exc}: {detail}" if detail else str(exc)) from exc
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if self._closed and task is not None and not task.cancelling():
                raise WorkerFailed("pool closed during call") from exc
            raise
        finally:
            logging.getLogger(__name__).info(
                "Pool operation=%s queue_ms=%.3f execution_ms=%.3f",
                operation, queue_seconds * 1000, (time.monotonic() - execution_started) * 1000,
            )
            try:
                async with self._condition:
                    if reusable and proc.returncode is None and not self._closed:
                        worker.state = WorkerState.IDLE
                        worker.timer = asyncio.create_task(self._expire_idle(worker))
                        self._condition.notify_all()
                    else:
                        reusable = False
            except BaseException:
                await self._wait_cleanup(self._discard(worker))
                raise
            if not reusable and worker.state is not WorkerState.REAP_FAILED:
                await self._wait_cleanup(self._discard(worker))

    async def close(self):
        async with self._condition:
            self._closed = True
            workers = list(self._workers.values())
            timers = [worker.timer for worker in workers if worker.timer is not None]
            for timer in timers:
                timer.cancel()
            self._condition.notify_all()
        # Signal all children at once, including any already being reaped.
        await terminate_children([worker.proc for worker in workers], self.cancel_grace)
        await asyncio.gather(*timers, return_exceptions=True)
        await asyncio.gather(*(self._discard(worker) for worker in workers))
        async with self._condition:
            await self._condition.wait_for(lambda: self._reserved == 0 and not self._workers)
        if self._pending_cleanup:
            await asyncio.gather(*(asyncio.shield(t) for t in list(self._pending_cleanup)))


_pool: AgentPool | None = None
_shutdown = False


def activate() -> None:
    """Open admission for a new application lifespan after all children were reaped."""
    global _shutdown
    if _pool is not None:
        raise PoolError("previous pool has not completed shutdown")
    _shutdown = False


def live_children() -> int:
    return len(_pool._workers) + _pool._reserved if _pool is not None else 0


def start(*, limit: int | None = None) -> AgentPool | None:
    global _pool
    if _shutdown:
        return None
    if _pool is None:
        _pool = AgentPool(limit=limit)
    elif _pool._closed:
        raise PoolClosed("previous pool has not completed shutdown")
    elif limit is not None and _pool.limit != limit:
        raise PoolError("existing pool has a different concurrency limit")
    return _pool


async def shutdown() -> None:
    global _pool, _shutdown
    _shutdown = True
    pool = _pool
    if pool is not None:
        await pool.close()
        if _pool is pool:
            _pool = None
