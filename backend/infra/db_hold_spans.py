"""Temporary inclusive timings for the current thread's write hold.

Also the process-wide CPU, page-in and block I/O deltas across a hold: with the holder's own CPU
they tell a holder waiting while other threads ran (GIL or a lock) from a stalled process, paging
or disk reads and writes.
"""
from __future__ import annotations

import resource
import threading
import time
from contextlib import contextmanager
from typing import Iterator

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


Usage = resource.struct_rusage


def usage() -> Usage:
    """This process's resource usage now: one getrusage call."""
    return resource.getrusage(resource.RUSAGE_SELF)


def format_usage(started: Usage | None) -> str:
    """Process CPU (user + system, all threads), major faults (page-ins) and block I/O since ``started``."""
    if started is None:
        return ""
    now = usage()
    cpu = (now.ru_utime + now.ru_stime) - (started.ru_utime + started.ru_stime)
    return (f" proc_cpu={cpu:.3f}s majflt={now.ru_majflt - started.ru_majflt}"
            f" inblock={now.ru_inblock - started.ru_inblock} oublock={now.ru_oublock - started.ru_oublock}")


def format_spans(spans: dict[str, tuple[int, float]]) -> str:
    return ",".join(f"{name}:{count}/{seconds:.3f}s" for name, (count, seconds) in sorted(spans.items())) or "-"
