"""Temporary diagnostic: write every thread's Python stack to the service log while the event loop is stuck.

The server's log has silent stretches of 8-48 s in which no request finishes, and nothing in the
process records what the main thread was running. The loop stamps the time once a tick; one watcher
thread wakes once a tick and, when the stamp is older than ``STALL_SECONDS``, writes a header line
and every thread's stack (faulthandler) to stderr, which every launch mode sends to the service log.
The loop's own cost is one attribute write a tick: it never starts, stops or waits on a thread.
When the loop resumes, one WARNING line gives the stall's length and says whether this stall's dump was
written and, if not, why (resumed before the watcher's check, the watcher was still reading memory for an
earlier stall, dumps used up, or the write failed).
Right after each dump the same watcher writes a second block on the same fd: the ``TOP_MEMORY_LINES``
programs holding the most resident memory, largest first, each with its memory in MB, its process id and
the start of its name (never a command line, path, environment or user), and a header saying how many
processes were read and how many could not be read. A reading or a write that fails costs that block
alone: the error goes on one line and the recorder keeps running. The reading has no time limit, so a slow
one can cost a stall that begins during it its dump; that stall's line says so. Every dump is bounded, the block being at most
``TOP_MEMORY_LINES`` lines plus one header, so ``MAX_DUMPS`` dumps add at most that much per launch and the
service log rotates on top of it (infra.service_log_rotation). No database, no lock, no new process.

Remove this module, its start line, its RUNTIME_LOOP_TASKS entry, its conftest suspension and the
shutdown-scope count bump once the stall cause is named; the memory block goes with the module, since it
is only lines on the same fd: cebertowicz/corsia#3953.
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import math
import os
import sys
import threading
import time

import psutil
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
# Basis: this is a shortlist to read next to the stacks, not a limit on what is measured; every process
# is still read and counted, and 10 lines is what one can hold in mind while reading a freeze dump.
TOP_MEMORY_LINES = 10
# Basis: psutil swaps a name of 15 or more characters for the first word of the process's command line when
# that starts with the same text, and a program can put anything there. The first 15 characters are always
# the system's own short name, so nothing past them is written.
NAME_CHARS = 15


class _Beat:
    """Shared between the loop and the watcher; plain attribute writes, no lock.

    ``at`` is the loop's last stamp, ``dumped_for`` the stamp of the stall last dumped, and ``error``
    why writing a dump failed, which stops the watcher; the loop reports it on resume. ``memory_until`` is
    when the last memory reading ended (infinite while one runs), and ``memory_error`` why its block could
    not be written, which stops nothing.
    """

    def __init__(self) -> None:
        self.at = time.monotonic()
        self.dumps = 0
        self.dumped_for = -1.0
        self.error: str | None = None
        self.memory_until = -math.inf
        self.memory_error: str | None = None


def _memory_block() -> bytes:
    """One block naming the programs holding the most resident memory, for the fd the dump went to.

    Read on the caller's thread, so it must be the watcher's: a process that ends or refuses while being
    read counts as not readable, and a failure of the whole reading costs only this block.
    """
    rows: list[tuple[int, int, str]] = []
    unreadable = 0
    try:
        for process in psutil.process_iter():
            try:
                name = os.path.basename(process.name())[:NAME_CHARS]
                rows.append((process.memory_info().rss, process.pid, name))
            except (psutil.Error, OSError):
                unreadable += 1
        rows.sort(key=lambda row: row[0], reverse=True)
        lines = [f"memory by program at this stall ({len(rows)} read, {unreadable} not readable):\n"]
        # A name is whatever bytes the program chose, sometimes cut inside a character; repr() escapes what
        # cannot be encoded and any line break.
        lines += [f"  {rss / 1024 / 1024:.1f} MB  pid {pid}  {name!r}\n" for rss, pid, name in rows[:TOP_MEMORY_LINES]]
        return "".join(lines).encode()
    except Exception as exc:
        # Only the type, never its message: a message can carry a path or a command line.
        return f"memory by program at this stall could not be read ({type(exc).__name__})\n".encode()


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
        # After the stacks and on this thread, so the memory reading can never delay them.
        beat.memory_until = math.inf
        try:
            os.write(fd, _memory_block())
            beat.memory_error = None
        except OSError as exc:
            beat.memory_error = f"{type(exc).__name__}: {exc}"
        beat.memory_until = time.monotonic()


def _dump_note(beat: _Beat, stamp: float) -> str:
    """Say whether the stall that began at ``stamp`` has a dump, and if not, why."""
    note = _stack_note(beat, stamp)
    if beat.memory_error is not None:
        note += f"; the last memory block could not be written ({beat.memory_error})"
    return note


def _stack_note(beat: _Beat, stamp: float) -> str:
    if beat.error is not None:
        return f"no stack dump: writing one failed ({beat.error}), so the recorder has stopped"
    if beat.dumped_for == stamp:
        return f"'event loop stuck' dump {beat.dumps} of {MAX_DUMPS} above shows every thread's stack"
    if beat.dumps >= MAX_DUMPS:
        return f"no stack dump: all {MAX_DUMPS} dumps for this process are used"
    if beat.memory_until > stamp + STALL_SECONDS:
        return "no stack dump: the watcher was still reading memory by program for an earlier stall"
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
