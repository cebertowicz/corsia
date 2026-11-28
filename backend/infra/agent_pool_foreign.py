"""Reap pool children without touching another event loop's futures."""
import asyncio
import logging
import os
import signal
import time


async def close_foreign(pool):
    """Close on the owner loop where possible, or reap directly after misuse."""
    from infra.agent_pool import PoolError

    logging.getLogger("infra.agent_pool").error(
        "Closing pool from foreign loop %r; owner loop is %r", asyncio.get_running_loop(), pool._loop,
    )
    if pool._loop.is_running():
        future = asyncio.run_coroutine_threadsafe(pool.close(), pool._loop)
        try:
            await asyncio.wait_for(asyncio.wrap_future(future), 2 * pool.cancel_grace + 1)
            return
        except asyncio.TimeoutError:
            future.cancel()
    # A closed owner loop cannot close its asyncio pipe transports. Their
    # destructors may warn; never touch their private transport state here.
    pool._closed = True
    terminate_foreign_children([proc.pid for proc in pool._workers], pool.cancel_grace)
    if pool._reserved:
        raise PoolError("foreign-loop close cannot account for pending worker spawns")
    pool._workers.clear()


def _remaining(pids):
    live = set()
    for pid in pids:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == 0:
                live.add(pid)
        except ChildProcessError:
            pass  # The owning child watcher already reaped it.
    return live


def _signal(pids, sig):
    for pid in _remaining(pids):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def _wait(pids, seconds):
    deadline = time.monotonic() + seconds
    while live := _remaining(pids):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return live
        time.sleep(min(0.01, remaining))
    return set()


def terminate_foreign_children(pids, grace):
    """TERM all owned children, then KILL and reap survivors within a bound."""
    _signal(pids, signal.SIGTERM)
    remaining = _wait(pids, grace)
    _signal(remaining, signal.SIGKILL)
    if _wait(remaining, max(grace, 0.1)):
        raise RuntimeError("foreign-loop pool children could not be reaped")
