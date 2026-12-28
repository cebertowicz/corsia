"""Process-wide page-in, device-read and scheduling counters for one measurement window.

A slow request is either computing or waiting, and the database lane totals do
not say which. These two kernel counters do: how many pages this process had to
bring in during the window, and how many bytes it took from the storage layer
rather than from the cache. Both are read the same way on every thread, so they
belong to the whole process and not to one request - which is why the log fields
that carry them are named ``proc_``.

macOS keeps them per process in ``struct rusage_info_v4`` (``<sys/resource.h>``)
and answers them from the task, so one call is exact and cheap. Other platforms
have no counterpart here: :func:`snapshot` returns ``None`` and the caller says
so in its own words instead of printing a figure that never moves.
:func:`disk_read_bytes` answers the second counter alone, and on Linux too, where
``/proc/self/io`` keeps it. :func:`disk_bytes` answers, on macOS only, what any
one process has read from and written to the device.

:func:`counters` adds, from the same call, what the scheduler did with the process:
its CPU time, its runnable time and its CPU time in the low scheduling classes. Only
the two write-lock diagnostics print those (:func:`format_hold`, :func:`format_minute`),
and they go when those lines go: see the dated note above
``WRITE_TRANSACTION_SLOW_SECONDS`` in ``infra.database``.
"""

from __future__ import annotations

import ctypes
import os
import threading
from typing import Any, Callable, NamedTuple

_RUSAGE_INFO_V2 = 2  # the first flavour carrying ri_diskio_bytesread; 160 bytes
_RUSAGE_INFO_V4 = 4  # the first flavour carrying ri_runnable_time; 296 bytes, and it starts with the V2 fields
_RUSAGE_BYTES = 512  # more than either flavour asked for (<sys/resource.h>)
_USER_TIME_OFFSET = 16  # ri_user_time; this and every time below is in mach ticks
_SYSTEM_TIME_OFFSET = 24  # ri_system_time
_PAGEINS_OFFSET = 48  # ri_pageins: pages brought in by fault
_DISK_READ_OFFSET = 144  # ri_diskio_bytesread: bytes read from the device
# struct rusage_info_v2, <sys/resource.h> lines 236-256: a 16-byte uuid, then 8-byte fields, ending with
# ri_diskio_bytesread (line 254) and ri_diskio_byteswritten (line 255), 160 bytes in all.
_DISK_WRITE_OFFSET = 152  # ri_diskio_byteswritten: bytes written to the device
_QOS_MAINTENANCE_OFFSET = 168  # ri_cpu_time_qos_maintenance
_QOS_BACKGROUND_OFFSET = 176  # ri_cpu_time_qos_background
_QOS_UTILITY_OFFSET = 184  # ri_cpu_time_qos_utility
_RUNNABLE_TIME_OFFSET = 288  # ri_runnable_time: time ready to run, INCLUDING the time spent on a core
_FIELD = ctypes.c_uint64


class Scheduling(NamedTuple):
    """Seconds since process start, each summed over the process's threads."""

    cpu: float  # user + system
    runnable: float  # ready to run, on a core or not
    low_class_cpu: float  # the part of the CPU spent in the utility, background and maintenance classes


class Counters(NamedTuple):
    pageins: int
    disk_read_bytes: int
    scheduling: Scheduling | None  # None when the kernel refuses flavour 4 or gives no timebase


_Reader = Callable[[], "Counters | None"]  # None when the call fails


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _tick_seconds(library: Any) -> float | None:
    """Seconds in one mach tick on this machine (it differs by processor), or None when unknown."""
    timebase = _Timebase()
    try:
        refused = library.mach_timebase_info(ctypes.byref(timebase))
    except AttributeError:
        return None
    return None if refused or not timebase.denom else timebase.numer / timebase.denom / 1e9


def _bind_call(library: Any) -> Any | None:
    """``proc_pid_rusage`` with its argument types set, or None when the library has no such call."""
    try:
        call = library.proc_pid_rusage
    except AttributeError:
        return None
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    call.restype = ctypes.c_int
    return call


def _bind_darwin(library: Any = None) -> _Reader | None:
    """Return a reader for this process, or None when the call is unavailable.

    The kernel wants the *address of the struct* as its third argument. Handing
    it the address of a pointer variable instead - the reading an
    ``rusage_info_t *`` declaration invites - makes it write a 296-byte struct
    into 8 bytes, which corrupts the heap or faults immediately. The buffer is
    therefore allocated here and passed straight through.

    A kernel that refuses flavour 4 is asked for flavour 2, so the two older
    counters keep answering and only the scheduling figures go missing.
    """
    try:
        library = library or ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None
    call = _bind_call(library)
    if call is None:
        return None
    pid = os.getpid()
    tick = _tick_seconds(library)

    def read() -> Counters | None:
        address = _struct_address()
        if address is None:
            return None

        def field(offset: int) -> int:
            return _FIELD.from_address(address + offset).value

        scheduling = None
        if call(pid, _RUSAGE_INFO_V4, address) == 0:
            if tick is not None:
                scheduling = Scheduling(
                    cpu=(field(_USER_TIME_OFFSET) + field(_SYSTEM_TIME_OFFSET)) * tick,
                    runnable=field(_RUNNABLE_TIME_OFFSET) * tick,
                    low_class_cpu=(field(_QOS_UTILITY_OFFSET) + field(_QOS_BACKGROUND_OFFSET)
                                   + field(_QOS_MAINTENANCE_OFFSET)) * tick,
                )
        elif call(pid, _RUSAGE_INFO_V2, address) != 0:
            return None
        return Counters(field(_PAGEINS_OFFSET), field(_DISK_READ_OFFSET), scheduling)

    return read


_buffers = threading.local()


def _struct_address() -> int | None:
    """This thread's rusage buffer, kept alive by the thread itself.

    The free-threaded build can take two windows at once, so the buffer is per
    thread: one shared buffer would let a second read overwrite the first.
    """
    try:
        return _buffers.address
    except AttributeError:
        pass
    buffer = ctypes.create_string_buffer(_RUSAGE_BYTES)
    _buffers.buffer = buffer
    _buffers.address = ctypes.addressof(buffer)
    return _buffers.address


_READ: _Reader | None = _bind_darwin() if os.uname().sysname == "Darwin" else None
_CALL: Any | None = None if _READ is None else _bind_call(ctypes.CDLL(None, use_errno=True))


def disk_bytes_available() -> bool:
    """Whether this platform can answer :func:`disk_bytes` at all."""
    return _CALL is not None


def disk_bytes(pid: int) -> tuple[int, int] | None:
    """``(bytes read, bytes written)`` on the device by process ``pid`` since it started.

    ``None`` when the kernel refuses (no such process, or one this process may not
    inspect) and on every platform but macOS.
    """
    if _CALL is None:
        return None
    address = _struct_address()  # passed as it is: see _bind_darwin on what a pointer to it would do
    if address is None or _CALL(pid, _RUSAGE_INFO_V2, address) != 0:
        return None
    read, written = (_FIELD.from_address(address + offset).value for offset in (_DISK_READ_OFFSET, _DISK_WRITE_OFFSET))
    return read, written


def available() -> bool:
    """Whether this platform answers the two counters here."""
    return _READ is not None


def counters() -> Counters | None:
    """Every counter this process has, from one kernel call; ``None`` where the platform keeps none."""
    return None if _READ is None else _READ()


def snapshot() -> tuple[int, int] | None:
    """Return ``(pages brought in, bytes read from the device)`` for this process.

    Both count from process start, so a window's figure is the difference between
    two snapshots. ``None`` means this platform keeps no such counter, which is
    not the same as zero: a caller must not print zero for it.
    """
    reading = counters()
    return None if reading is None else reading[:2]


def disk_read_bytes() -> int | None:
    """Bytes this process has read from the storage device since it started, or ``None`` when unknown."""
    if _READ is not None:
        reading = _READ()
        return None if reading is None else reading.disk_read_bytes
    try:
        with open("/proc/self/io", encoding="ascii") as counters:
            return next((int(line.split()[1]) for line in counters if line.startswith("read_bytes:")), None)
    except OSError:  # no /proc, or a container that hides it
        return None


def format_window(started: tuple[int, int] | None) -> str:
    """Return the two ``proc_`` fields for the window that began at ``started``.

    Both figures are for the whole process, not for the caller's request: on a busy
    machine another thread's read moves them too. An empty string means this
    platform has no counter, and the caller prints no field rather than a zero one.
    """
    if started is None:
        return ""
    now = snapshot()
    return "" if now is None else _format_pair(started, now)


def _format_pair(started: tuple[int, int], now: tuple[int, int]) -> str:
    pageins = max(0, now[0] - started[0])
    disk_read_kb = max(0, now[1] - started[1]) // 1024
    return f" proc_pageins={pageins} proc_disk_read_kb={disk_read_kb}"


def _scheduled(started: Counters, now: Counters) -> tuple[float, float, float] | None:
    """``(CPU, core wait, low-class CPU)`` seconds between two readings, or None when either lacks them.

    Core wait is the runnable time less the CPU time, both from the same two readings: the
    kernel's runnable time covers a thread on a core as well as one ready and waiting. It is
    time ready to run and not on a core, for any reason: no core was free, or the system held
    the thread back. It does not say which. It is summed over the process's threads, so it can
    exceed the window's own length. A thread blocked on a lock or on I/O adds nothing to it.
    """
    if started.scheduling is None or now.scheduling is None:
        return None
    cpu, runnable, low_class_cpu = (after - before for before, after in zip(started.scheduling, now.scheduling))
    return max(0.0, cpu), max(0.0, runnable - cpu), max(0.0, low_class_cpu)


def format_hold(started: Counters | None) -> str:
    """The slow-hold warning's ``proc_`` fields since ``started``: the ``format_window`` pair, then scheduling."""
    now = counters()
    if started is None or now is None:
        return ""
    pair = _format_pair(started[:2], now[:2])
    scheduled = _scheduled(started, now)
    if scheduled is None:
        return pair
    _, core_wait, low_class_cpu = scheduled
    return f"{pair} proc_core_wait={core_wait:.3f}s proc_low_class_cpu={low_class_cpu:.3f}s"


def format_minute(started: Counters | None, now: Counters | None) -> str:
    """The lock window line's scheduling fields between two readings, or nothing when either lacks them."""
    scheduled = None if started is None or now is None else _scheduled(started, now)
    if scheduled is None:
        return ""
    cpu, core_wait, low_class_cpu = scheduled
    return (f" proc_cpu_seconds={cpu:.2f} proc_core_wait_seconds={core_wait:.2f}"
            f" proc_low_class_cpu_seconds={low_class_cpu:.2f}")
