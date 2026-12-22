"""Temporary diagnostic: write every thread's Python stack to the service log while the event loop is stuck.

The server's log has silent stretches of 8-48 s in which no request finishes, and nothing in the
process records what the main thread was running. The loop stamps the time once a tick; one watcher
thread wakes once a tick and, when the stamp is older than ``STALL_SECONDS``, writes a header line
and every thread's stack (faulthandler) to stderr, which every launch mode sends to the service log.
The loop's own cost is one attribute write a tick: it never starts, stops or waits on a thread.
When the loop resumes, one WARNING line gives the stall's length and says whether this stall's dump was
written and, if not, why (resumed before the watcher's check, dumps used up, or the write failed).
No database, no lock, no new process.

Remove this module, its start line, its RUNTIME_LOOP_TASKS entry, its conftest suspension and the
shutdown-scope count bump once the stall cause is named: cebertowicz/corsia#3953.
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import os
import sys
import threading
import time

from loguru import logger

# Basis: the slow-request line flags any request over 5 s, and the freezes this is meant to explain
# ran 8-48 s, so 5 s catches every one of them; a lower bar would also dump ordinary 1-4 s hiccups.
STALL_SECONDS = 5.0
# Basis: a stall is dumped at most one tick after it passes STALL_SECONDS (here 5-6 s). A tick costs
# the loop one attribute write and the watcher one timed wait, so the value only trades detection
# delay against wake-ups of an idle thread; 1 s keeps the delay small next to the 5 s bar.
TICK_SECONDS = 1.0
# Basis: faulthandler limits each dump to 100 threads x 100 frames, and this caps how many dumps
# one process (one launch) can add; 50 is over five times the most freezes seen in the worst day
# measured (9). The service log rotates at a size cap (infra.service_log_rotation), so this is a
# per-launch budget rather than the only bound on what the log holds.
MAX_DUMPS = 50


class _Beat:
    """Shared between the loop and the watcher; plain attribute writes, no lock.

    ``at`` is the loop's last stamp, ``dumped_for`` the stamp of the stall last dumped, and ``error``
    why writing a dump failed, which stops the watcher; the loop reports it on resume.
    """

    def __init__(self) -> None:
        self.at = time.monotonic()
        self.dumps = 0
        self.dumped_for = -1.0
        self.error: str | None = None


def _watch(beat: _Beat, stop: threading.Event, fd: int, main_ident: int) -> None:
    while not stop.wait(TICK_SECONDS):
        at = beat.at
        stuck = time.monotonic() - at
        if stuck < STALL_SECONDS or at == beat.dumped_for or beat.dumps >= MAX_DUMPS or stop.is_set():
            continue
        beat.dumped_for = at
        beat.dumps += 1
        header = (
            f"event loop stuck {stuck:.1f} s; every thread's stack follows, main thread 0x{main_ident:016x} "
            f"(dump {beat.dumps} of {MAX_DUMPS})\n"
        )
        try:
            os.write(fd, header.encode())
            faulthandler.dump_traceback(file=fd, all_threads=True)
        except OSError as exc:
            beat.error = f"{type(exc).__name__}: {exc}"
            return


def _dump_note(beat: _Beat, stamp: float) -> str:
    """Say whether the stall that began at ``stamp`` has a dump, and if not, why."""
    if beat.error is not None:
        return f"no stack dump: writing one failed ({beat.error}), so the recorder has stopped"
    if beat.dumped_for == stamp:
        return f"'event loop stuck' dump {beat.dumps} of {MAX_DUMPS} above shows every thread's stack"
    if beat.dumps >= MAX_DUMPS:
        return f"no stack dump: all {MAX_DUMPS} dumps for this process are used"
    return "no stack dump: the loop resumed before the watcher's next check"


async def loop_stall_stacks_loop() -> None:
    """Stamp the loop each tick for the watcher thread; log each stall once the loop resumes."""
    loop = asyncio.get_running_loop()
    try:
        fd = sys.stderr.fileno()
    except (AttributeError, ValueError, OSError, io.UnsupportedOperation) as exc:
        logger.warning("event loop stall stacks unavailable: {}: {}", type(exc).__name__, exc)
        return
    beat = _Beat()
    stop = threading.Event()
    main_ident = threading.get_ident()
    watcher = threading.Thread(
        target=_watch, args=(beat, stop, fd, main_ident), name="loop-stall-stacks", daemon=True
    )
    watcher.start()
    try:
        while True:
            stamp = time.monotonic()
            beat.at = stamp
            armed = loop.time()
            await asyncio.sleep(TICK_SECONDS)
            stalled = loop.time() - armed
            if stalled >= STALL_SECONDS:
                logger.warning("event loop stalled {:.1f} s; {}", stalled, _dump_note(beat, stamp))
    finally:
        stop.set()
