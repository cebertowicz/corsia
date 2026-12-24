"""Process-wide page-in and device-read counters for one measurement window.

A slow request is either computing or waiting, and the database lane totals do
not say which. These two kernel counters do: how many pages this process had to
bring in during the window, and how many bytes it took from the storage layer
rather than from the cache. Both are read the same way on every thread, so they
belong to the whole process and not to one request - which is why the log fields
that carry them are named ``proc_``.

macOS keeps them per process in ``struct rusage_info_v2`` (``<sys/resource.h>``)
and answers them from the task, so one call is exact and cheap. Other platforms
have no counterpart here: :func:`snapshot` returns ``None`` and the caller says
so in its own words instead of printing a figure that never moves.
:func:`disk_read_bytes` answers the second counter alone, and on Linux too, where
``/proc/self/io`` keeps it.
"""

from __future__ import annotations

import ctypes
import os
import threading
from typing import Callable

_RUSAGE_INFO_V2 = 2  # the first flavour carrying ri_diskio_bytesread
_RUSAGE_BYTES = 512  # more than struct rusage_info_v2, 160 bytes (<sys/resource.h>), the flavour asked for
_PAGEINS_OFFSET = 48  # ri_pageins: pages brought in by fault
_DISK_READ_OFFSET = 144  # ri_diskio_bytesread: bytes read from the device
_FIELD = ctypes.c_uint64
_Reader = Callable[[], "tuple[int, int] | None"]  # (pages brought in, bytes read); None when the call fails


def _bind_darwin() -> _Reader | None:
    """Return a reader for this process, or None when the call is unavailable.

    The kernel wants the *address of the struct* as its third argument. Handing
    it the address of a pointer variable instead - the reading an
    ``rusage_info_t *`` declaration invites - makes it write a 160-byte struct
    into 8 bytes, which corrupts the heap or faults immediately. The buffer is
    therefore allocated here and passed straight through.
    """
    try:
        library = ctypes.CDLL(None, use_errno=True)
        call = library.proc_pid_rusage
    except (AttributeError, OSError):
        return None
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    call.restype = ctypes.c_int
    pid = os.getpid()

    def read() -> tuple[int, int] | None:
        address = _struct_address()
        if address is None or call(pid, _RUSAGE_INFO_V2, address) != 0:
            return None
        return (
            _FIELD.from_address(address + _PAGEINS_OFFSET).value,
            _FIELD.from_address(address + _DISK_READ_OFFSET).value,
        )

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


def available() -> bool:
    """Whether this platform answers the two counters here."""
    return _READ is not None



def snapshot() -> tuple[int, int] | None:
    """Return ``(pages brought in, bytes read from the device)`` for this process.

    Both count from process start, so a window's figure is the difference between
    two snapshots. ``None`` means this platform keeps no such counter, which is
    not the same as zero: a caller must not print zero for it.
    """
    return None if _READ is None else _READ()


def disk_read_bytes() -> int | None:
    """Bytes this process has read from the storage device since it started, or ``None`` when unknown."""
    if _READ is not None:
        reading = _READ()
        return None if reading is None else reading[1]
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
    if now is None:
        return ""
    pageins = max(0, now[0] - started[0])
    disk_read_kb = max(0, now[1] - started[1]) // 1024
    return f" proc_pageins={pageins} proc_disk_read_kb={disk_read_kb}"
