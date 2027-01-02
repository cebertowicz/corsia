"""Temporary diagnostic: write every thread's Python stack to the service log while the event loop is stuck.

The server's log has silent stretches of 8-48 s in which no request finishes, and nothing in the
process records what the main thread was running. The loop stamps the time once a tick; one watcher
thread wakes once a tick and, when the stamp is older than ``STALL_SECONDS``, writes a header line
and every thread's stack (faulthandler) to stderr, which every launch mode sends to the service log.
The loop's own cost is one attribute write a tick: it never starts, stops or waits on a thread.
The all-threads dump stops at 100 threads, which can leave the loop's thread out, so the watcher also signals
that thread (SIGUSR2) to write its own stack into a pipe, and copies it to the log as a block labelled
"loop thread's own stack, dump N:", before the all-threads dump: on free-threaded Python that dump first
stops every thread, so a loop held in a C call that never detaches keeps the watcher there for the whole
stall. The handler (faulthandler) writes only to that pipe, in memory, never to the log, so a slow disk
cannot hold the loop in it; a stack larger than the pipe loses its outermost frames. If the thread has not
answered within ``OWN_STACK_WAIT_SECONDS`` (a signal does not interrupt every system call), one line says so,
the all-threads dump goes ahead and a later tick writes the block; a short silence after a piece of an answer
(``OWN_STACK_QUIET_SECONDS``) is taken as its end and a later tick writes any rest. Where the handler cannot be
set up or signalled, one line says so and the rest of the recorder works without it.
When the loop resumes, one WARNING line gives the stall's length and says whether this stall's dump was
written and, if not, why (resumed before the watcher's check, the watcher was still taking this stall's first
disk reading or still reading memory and disk for an earlier stall, dumps used up, or the write failed).
Right after each dump the same watcher writes a second block on the same fd: the ``TOP_MEMORY_LINES``
programs holding the most resident memory, largest first, each with its memory in MB, its process id and
the start of its name (never a command line, path, environment or user), and a header saying how many
processes were read and how many could not be read. A reading or a write that fails costs that block
alone: the error goes on one line and the recorder keeps running. The reading has no time limit, so a slow
one can cost a stall that begins during it its dump; that stall's line says so. Every dump is bounded, the block being at most
``TOP_MEMORY_LINES`` lines plus one header, so ``MAX_DUMPS`` dumps add at most that much per launch and the
service log rotates on top of it (infra.service_log_rotation). No database, no lock, no new process.
A third block follows (macOS only, see infra.proc_rusage): the ``TOP_DISK_LINES`` programs that read the most from the
disk and as many that wrote the most, under a header with the window's length and four counts: compared (in both
readings), started in the window (only in the second: listed with its whole counters, and marked), refused (counters
not read in a reading that had it) and ended or changed name. The first reading is taken on the first tick that finds
the stamp ``DISK_BASELINE_SECONDS`` old, the second after the dump's memory block, so the window lies inside the
freeze and can run past its end when the all-threads dump waits. A stall first seen already ``STALL_SECONDS`` old gets
one line saying there is no earlier reading; a platform without the counters, no reading and no line. Cost, on the
watcher thread: one walk of the process list each time the loop is two ticks late, dump or not, plus one per dump; a
first walk lasting past ``STALL_SECONDS`` delays that stall's dump, or loses it if the loop resumes first. At most one
header plus ``2 * TOP_DISK_LINES`` lines per dump. To remove it: ``_disk_sample``, ``_disk_block``, the first reading
and the block's write in ``_watch``, ``disk_error``, ``disk_first_for``, ``DISK_BASELINE_SECONDS``,
``TOP_DISK_LINES``, ``proc_rusage.disk_bytes`` and ``proc_rusage.disk_bytes_available``.

Remove this module, its start line, its RUNTIME_LOOP_TASKS entry, its conftest suspension and the
shutdown-scope count bump once the stall cause is named; the memory block goes with the module, since it
is only lines on the same fd, and so do the SIGUSR2 handler and its pipe:
cebertowicz/corsia#3953.
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import math
import os
import select
import signal
import sys
import threading
import time

import psutil
from loguru import logger

from infra import proc_rusage

# Basis: the slow-request line flags any request over 5 s, and the freezes this is meant to explain
# ran 8-48 s, so 5 s catches every one of them; a lower bar would also dump ordinary 1-4 s hiccups.
STALL_SECONDS = 5.0
# Basis: a stall is dumped at most one tick after it passes STALL_SECONDS (here 5-6 s). A tick costs
# the loop one attribute write and the watcher one timed wait, so the value only trades detection
# delay against wake-ups of an idle thread; 1 s keeps the delay small next to the 5 s bar.
TICK_SECONDS = 1.0
# Basis: the loop stamps once per TICK_SECONDS (the sleep in loop_stall_stacks_loop), so a stamp two ticks old
# means at least one stamp was missed; lower would walk the process list on ordinary jitter. A walk costs about
# 0.05 s (measured over 1,085 processes, nearly all refusing) on the watcher thread, never on the loop.
DISK_BASELINE_SECONDS = 2 * TICK_SECONDS
# Basis: faulthandler limits each dump to 100 threads x 100 frames, and this caps how many dumps
# one process (one launch) can add; 50 is over five times the most freezes seen in the worst day
# measured (9). The service log rotates at a size cap (infra.service_log_rotation), so this is a
# per-launch budget rather than the only bound on what the log holds.
MAX_DUMPS = 50
# Basis: this is a shortlist to read next to the stacks, not a limit on what is measured; every process
# is still read and counted, and 10 lines is what one can hold in mind while reading a freeze dump.
TOP_MEMORY_LINES = 10
# Basis: the same shortlist reasoning, halved because reads and writes each get their own list.
TOP_DISK_LINES = 5
# Basis: psutil swaps a name of 15 or more characters for the first word of the process's command line when
# that starts with the same text, and a program can put anything there. The first 15 characters are always
# the system's own short name, so nothing past them is written.
NAME_CHARS = 15
# Basis: the signalled thread must get a core to start answering. On the machine this was written for, a thread
# that always had work to do was measured left off a core for up to 295 ms at a time (load 54 to 66, 2026-12-25),
# so this is a round figure above that longest stop. In this module's tests on that machine the answer began
# between 0.03 ms and 12.3 ms after the signal (load average 40 to 90). The bound is spent in full only when the
# thread does not start answering in that time (it cannot take the signal, or it is off a core that long), and
# only then delays the all-threads dump by that much, on a stall already STALL_SECONDS old. An answer later than
# that is written by a later tick, so no work stops.
OWN_STACK_WAIT_SECONDS = 0.5
# Basis: the handler writes a stack as a run of small writes with no other work between them (CPython's traceback
# dump), so only a thread taken off its core mid-answer leaves a gap this long; the gaps themselves were not
# measured. Every dump spends this much once, as the silence after the last piece: 1% of TICK_SECONDS, so it
# cannot be told apart from detection's own spread of one tick. A thread taken off a core mid-answer for longer
# gets its block cut, and a later tick writes the rest under the same label, so nothing is lost unless the process
# ends first.
OWN_STACK_QUIET_SECONDS = 0.01

# The one pipe the loop thread's handler writes into, as (read end, write end). Never closed once the handler
# is registered, and the handler never unregistered: a late signal must not meet the default action (ending
# the process) or write into a reused descriptor.
_own_stack_pipe: tuple[int, int] | None = None


class _Beat:
    """Shared between the loop and the watcher; plain attribute writes, no lock.

    ``at`` is the loop's last stamp, ``dumped_for`` the stamp of the stall last dumped, and ``error``
    why writing a dump failed, which stops the watcher; the loop reports it on resume. ``readings_until`` is
    when the watcher's last memory or disk reading ended (infinite while one runs), ``disk_first_for`` the stamp
    the last first disk reading was taken under, and ``memory_error`` and ``disk_error`` why that block could not
    be written, which stops nothing. ``own_reader`` is the pipe the loop thread's own stack arrives on
    (None when unavailable) and ``own_dump`` the number of the last dump that asked for it.
    """

    def __init__(self) -> None:
        self.at = time.monotonic()
        self.dumps = 0
        self.dumped_for = -1.0
        self.error: str | None = None
        self.readings_until = -math.inf
        self.disk_first_for = -1.0
        self.memory_error: str | None = None
        self.disk_error: str | None = None
        self.own_reader: int | None = None
        self.own_dump = 0


def _own_stack_reader() -> int:
    """Set up the handler on first use, drop anything left in its pipe, and return the read end."""
    global _own_stack_pipe
    if _own_stack_pipe is None:
        read_end, write_end = os.pipe()
        try:
            os.set_blocking(read_end, False)
            os.set_blocking(write_end, False)
            faulthandler.register(signal.SIGUSR2, file=write_end, all_threads=False)
        except Exception:
            os.close(read_end)
            os.close(write_end)
            raise
        _own_stack_pipe = (read_end, write_end)
    try:
        os.read(_own_stack_pipe[0], 1 << 16)
    except BlockingIOError:
        pass
    return _own_stack_pipe[0]


def _drop_own_stack(beat: _Beat, fd: int, exc: Exception) -> None:
    """Stop asking for the loop thread's own stack and say so once; the rest of the recorder carries on."""
    beat.own_reader = None
    try:
        os.write(fd, f"loop thread's own stack is no longer recorded ({type(exc).__name__})\n".encode())
    except OSError:
        pass  # The log cannot be written; the next dump reports that itself.


def _ask_own_stack(beat: _Beat, fd: int, main_ident: int) -> None:
    if beat.own_reader is None:
        return
    beat.own_dump = beat.dumps
    try:
        signal.pthread_kill(main_ident, signal.SIGUSR2)
    except Exception as exc:
        _drop_own_stack(beat, fd, exc)


def _read_own_stack(reader: int, wait: float) -> bytes:
    """What the handler has put in the pipe, giving it ``wait`` seconds to start; empty when nothing is there.

    The handler writes a stack as many small writes, so once a piece is in, each next one is awaited too.
    """
    pipe = select.poll()  # Not select.select, which refuses a descriptor above 1023.
    pipe.register(reader, select.POLLIN)
    answer = b""
    while pipe.poll(wait * 1000):
        answer += os.read(reader, 1 << 16)
        wait = OWN_STACK_QUIET_SECONDS
    return answer


def _write_own_stack(beat: _Beat, fd: int, *, just_asked: bool = False) -> None:
    """Copy what the handler has put in the pipe to ``fd``, labelled with the dump that asked for it."""
    if beat.own_reader is None or not beat.own_dump:
        return
    label = f"loop thread's own stack, dump {beat.own_dump}:"
    try:
        answer = _read_own_stack(beat.own_reader, OWN_STACK_WAIT_SECONDS if just_asked else 0.0)
        if answer:
            os.write(fd, f"{label}\n".encode() + answer)
        elif just_asked:
            os.write(fd, f"{label} the loop thread has not answered yet\n".encode())
    except Exception as exc:
        _drop_own_stack(beat, fd, exc)


def _program_name(process: psutil.Process) -> str:
    """The only thing about a program the log gets besides numbers: see NAME_CHARS."""
    return os.path.basename(process.name())[:NAME_CHARS]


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
                name = _program_name(process)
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


# One reading of every process's disk counters: when it began, then pid -> (name, (read, written), or None
# when refused), or the type name of the error that stopped the whole reading.
_DiskSample = tuple[float, dict[int, tuple[str, tuple[int, int] | None]] | str]


def _disk_sample() -> _DiskSample:
    at = time.monotonic()
    try:
        programs: dict[int, tuple[str, tuple[int, int] | None]] = {}
        for process in psutil.process_iter():
            try:
                programs[process.pid] = (_program_name(process), proc_rusage.disk_bytes(process.pid))
            except (psutil.Error, OSError):
                programs[process.pid] = ("", None)
        return at, programs
    except Exception as exc:
        return at, type(exc).__name__  # Never its message, as in _memory_block.


def _disk_block(before: _DiskSample, after: _DiskSample) -> bytes:
    """One block naming the programs that read and wrote the most on the disk between two readings."""
    try:
        (started, first), (ended, second) = before, after
        if isinstance(first, str) or isinstance(second, str):
            error = first if isinstance(first, str) else second
            return f"disk by program at this stall could not be read ({error})\n".encode()
        rows: list[tuple[tuple[int, int], int, str, str]] = []  # (bytes read, bytes written), pid, name, mark
        compared = new = refused = gone = 0
        for pid in first.keys() | second.keys():
            # A program the first reading did not list counts from its own start, which is inside the window.
            name, start = first.get(pid, ("", (0, 0)))
            end_name, end = second.get(pid, ("", (0, 0)))
            # Refused is tested first: a refused reading may carry no name, so it cannot show a change of name.
            if start is None or end is None:
                refused += 1
            elif pid not in second or (pid in first and name != end_name):
                gone += 1
            else:
                compared += pid in first
                new += pid not in first
                mark = "" if pid in first else " (started in this window)"
                rows.append(((end[0] - start[0], end[1] - start[1]), pid, end_name, mark))
        lines = [
            f"disk by program at this stall, over {ended - started:.2f} s ({compared} compared, "
            f"{new} started in the window, {refused} refused, {gone} ended or changed name):\n"
        ]
        for column, label in enumerate(("read", "written")):
            top = sorted((row for row in rows if row[0][column] > 0), key=lambda row: row[0][column], reverse=True)
            lines += [
                f"  {label} {moved[column] / 1024 / 1024:.1f} MB  pid {pid}  {name!r}{mark}\n"
                for moved, pid, name, mark in top[:TOP_DISK_LINES]
            ]
        if len(lines) == 1:
            lines.append("  no program read or wrote\n" if rows else "  no program could be compared\n")
        return "".join(lines).encode()
    except Exception as exc:
        return f"disk by program at this stall could not be read ({type(exc).__name__})\n".encode()


def _watch(beat: _Beat, stop: threading.Event, fd: int, main_ident: int) -> None:
    has_disk = proc_rusage.disk_bytes_available()
    first_disk: _DiskSample | None = None  # The reading taken under the stamp beat.disk_first_for.
    while not stop.wait(TICK_SECONDS):
        _write_own_stack(beat, fd)  # A late answer to an earlier dump.
        at = beat.at
        stuck = time.monotonic() - at
        # Below STALL_SECONDS only: on the tick that writes a dump, no walk goes ahead of the stacks.
        due = has_disk and DISK_BASELINE_SECONDS <= stuck < STALL_SECONDS and beat.dumps < MAX_DUMPS
        if due and beat.disk_first_for != at:
            # Both set before the walk: the loop can resume, and read them, while it is still running.
            beat.disk_first_for, beat.readings_until = at, math.inf
            first_disk = _disk_sample()
            beat.readings_until = time.monotonic()
        if stuck < STALL_SECONDS or at == beat.dumped_for or beat.dumps >= MAX_DUMPS or stop.is_set():
            continue
        beat.dumped_for = at
        beat.dumps += 1
        header = (
            f"event loop stuck {stuck:.1f} s; every thread's stack follows, main thread 0x{main_ident:016x} "
            f"(dump {beat.dumps} of {MAX_DUMPS}) at {time.strftime('%H:%M:%S', time.gmtime())} UTC\n"
        )
        try:
            os.write(fd, header.encode())
            _ask_own_stack(beat, fd, main_ident)
            # Before the all-threads dump, which can wait out the whole stall.
            _write_own_stack(beat, fd, just_asked=True)
            faulthandler.dump_traceback(file=fd, all_threads=True)
        except OSError as exc:
            beat.error = f"{type(exc).__name__}: {exc}"
            return
        # After the stacks and on this thread, so neither reading below can delay them.
        beat.readings_until = math.inf
        try:
            os.write(fd, _memory_block())
            beat.memory_error = None
        except OSError as exc:
            beat.memory_error = f"{type(exc).__name__}: {exc}"
        # The second reading follows the memory block's write, so it cannot delay that block.
        if has_disk:
            try:
                if first_disk is not None and beat.disk_first_for == at:
                    os.write(fd, _disk_block(first_disk, _disk_sample()))
                else:
                    os.write(fd, b"disk by program at this stall: no earlier reading to compare with\n")
                beat.disk_error = None
            except OSError as exc:
                beat.disk_error = f"{type(exc).__name__}: {exc}"
        beat.readings_until = time.monotonic()


def _dump_note(beat: _Beat, stamp: float) -> str:
    """Say whether the stall that began at ``stamp`` has a dump, and if not, why."""
    note = _stack_note(beat, stamp)
    if beat.memory_error is not None:
        note += f"; the last memory block could not be written ({beat.memory_error})"
    if beat.disk_error is not None:
        note += f"; the last disk block could not be written ({beat.disk_error})"
    return note


def _stack_note(beat: _Beat, stamp: float) -> str:
    if beat.error is not None:
        return f"no stack dump: writing one failed ({beat.error}), so the recorder has stopped"
    if beat.dumped_for == stamp:
        return f"'event loop stuck' dump {beat.dumps} of {MAX_DUMPS} above shows every thread's stack"
    if beat.dumps >= MAX_DUMPS:
        return f"no stack dump: all {MAX_DUMPS} dumps for this process are used"
    if beat.readings_until > stamp + STALL_SECONDS:
        if beat.disk_first_for == stamp:
            return "no stack dump: the watcher was still taking this stall's first disk reading"
        return "no stack dump: the watcher was still reading memory and disk by program for an earlier stall"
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
    try:
        beat.own_reader = _own_stack_reader()
    except Exception as exc:
        logger.warning("event loop stall stacks: the loop thread's own stack is unavailable ({})", type(exc).__name__)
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
