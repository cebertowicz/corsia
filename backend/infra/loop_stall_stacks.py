"""Temporary diagnostic: write every thread's Python stack to the service log while the event loop is stuck.

The server's log has silent stretches of 8-48 s in which no request finishes, and nothing in the
process records what the main thread was running. This loop re-arms faulthandler's watchdog every
second. If the loop cannot get back to re-arm it within ``STALL_SECONDS``, faulthandler's own C
thread writes every thread's stack to stderr, which every launch mode sends to the service log.
When the loop resumes, one WARNING line gives the stall's length, so the dump above it can be
matched to the gap. No database, no lock, no new process; at most ``MAX_DUMPS`` dumps per process.

Remove this module and its one start line once the stall cause is named.
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import sys

from loguru import logger

STALL_SECONDS = 5.0
TICK_SECONDS = 1.0
MAX_DUMPS = 50


async def loop_stall_stacks_loop() -> None:
    """Re-arm the stack dump each tick; log each stall the dump covered; stop after MAX_DUMPS."""
    loop = asyncio.get_running_loop()
    dumps = 0
    try:
        while dumps < MAX_DUMPS:
            try:
                faulthandler.dump_traceback_later(STALL_SECONDS, repeat=False, file=sys.stderr, exit=False)
            except (ValueError, OSError, io.UnsupportedOperation, RuntimeError) as exc:
                logger.warning("event loop stall stacks unavailable: {}: {}", type(exc).__name__, exc)
                return
            armed = loop.time()
            await asyncio.sleep(TICK_SECONDS)
            stalled = loop.time() - armed
            if stalled >= STALL_SECONDS:
                dumps += 1
                logger.warning(
                    "event loop stalled {:.1f} s; every thread's stack at {:.0f} s is the 'Timeout' dump just above "
                    "(dump {} of {})", stalled, STALL_SECONDS, dumps, MAX_DUMPS,
                )
    finally:
        faulthandler.cancel_dump_traceback_later()
