"""Temporary inclusive timings for the current thread's write hold.

Also the process-wide CPU, page-in, block I/O and device-read deltas across a hold: with the
holder's own CPU they tell a holder waiting while other threads ran (GIL or a lock) from a stalled
process, paging or disk reads and writes.
"""
from __future__ import annotations

import resource
import threading
import time
from contextlib import contextmanager
from typing import Iterator

import infra.gc_totals as gc_totals  # mypy resolves a new submodule only this way
from infra import proc_rusage

_local = threading.local()


def begin() -> dict[str, tuple[int, float]]:
    spans: dict[str, tuple[int, float]] = {}
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    stack.append(spans)
    return spans


def end() -> None:
    _local.stack.pop()


@contextmanager
def span(name: str) -> Iterator[None]:
    stack = getattr(_local, "stack", ())
    if not stack:
        yield
        return
    spans = stack[-1]
    started = time.monotonic()
    try:
        yield
    finally:
        elapsed = time.monotonic() - started
        count, total = spans.get(name, (0, 0.0))
        spans[name] = (count + 1, total + elapsed)


# One sampling of the hold's window: the process's getrusage reading, proc_rusage's
# counters, which are None where the platform keeps none, and the collections so far.
Usage = tuple[resource.struct_rusage, proc_rusage.Counters | None, tuple[int, float]]


def usage() -> Usage:
    """This process's resource usage now: one getrusage call, one proc_rusage read and the gc totals."""
    return resource.getrusage(resource.RUSAGE_SELF), proc_rusage.counters(), gc_totals.totals.read()


def format_usage(started: Usage | None) -> str:
    """Process CPU (user + system, all threads), major faults (page-ins), block I/O and the
    device reads taken since ``started``.

    ``inblock``/``oublock`` come from ``getrusage``. On macOS the kernel (XNU) never fills
    ``ru_inblock``/``ru_oublock``, so there ``inblock=0`` is not evidence of no disk wait; on
    Linux they do move. ``proc_disk_read_kb`` is the device figure on macOS, rendered by
    ``proc_rusage.format_window`` so its names and units have one owner. Where the platform
    keeps no device counter no ``proc_`` field prints, rather than a zero one.
    """
    if started is None:
        return ""
    then, then_proc, _ = started
    return _format_getrusage(then) + proc_rusage.format_window(None if then_proc is None else then_proc[:2])


def format_hold(started: Usage | None) -> str:
    """``format_usage`` for the slow-hold warning, which also says whether the process's threads were
    waiting for a core (``proc_rusage.format_hold``) or stopped by a collection (``gc_totals``).
    """
    if started is None:
        return ""
    then, then_proc, then_gc = started
    return _format_getrusage(then) + proc_rusage.format_hold(then_proc) + gc_totals.format_hold(then_gc)


def _format_getrusage(then: resource.struct_rusage) -> str:
    now = resource.getrusage(resource.RUSAGE_SELF)
    cpu = (now.ru_utime + now.ru_stime) - (then.ru_utime + then.ru_stime)
    return (f" proc_cpu={cpu:.3f}s majflt={now.ru_majflt - then.ru_majflt}"
            f" inblock={now.ru_inblock - then.ru_inblock} oublock={now.ru_oublock - then.ru_oublock}")


def format_spans(spans: dict[str, tuple[int, float]]) -> str:
    return ",".join(f"{name}:{count}/{seconds:.3f}s" for name, (count, seconds) in sorted(spans.items())) or "-"
