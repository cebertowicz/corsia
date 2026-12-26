"""Temporary: how many garbage collections this process ran, and for how long.

On the free-threaded build a collection stops every thread, so a write hold that did
nothing may have sat through one. The seconds run from the interpreter's ``start``
callback to its ``stop``, which takes in any part of a collection that lets other
threads run: read them as the most the pause can have been. A collection is counted
in the window it ends in.

Remove this module with the slow-hold diagnostics that print it, by the date in the
note above ``WRITE_TRANSACTION_SLOW_SECONDS`` in ``infra.database``.
"""
from __future__ import annotations

import gc
from time import perf_counter
from typing import Any


class GcTotals:
    """Totals since process start. The interpreter runs one collection at a time, so ``on_gc`` has one writer."""

    def __init__(self) -> None:
        self.count = 0
        self.seconds = 0.0
        self.longest = 0.0  # since the last take_longest
        self._started: float | None = None

    def on_gc(self, phase: str, _info: dict[str, Any]) -> None:
        """Runs inside the collector, on whichever thread triggered it: attribute updates only, never a lock or a log."""
        if phase == "start":
            self._started = perf_counter()
        elif self._started is not None:
            elapsed = perf_counter() - self._started
            self._started = None
            self.count += 1
            self.seconds += elapsed
            if elapsed > self.longest:
                self.longest = elapsed

    def read(self) -> tuple[int, float]:
        return self.count, self.seconds

    def take_longest(self) -> float:
        """The longest collection since the last call. One ending during this call may be missed; no lock is worth it."""
        longest, self.longest = self.longest, 0.0
        return longest


totals = GcTotals()
gc.callbacks.append(totals.on_gc)


def format_hold(started: tuple[int, float]) -> str:
    """`` gc=<collections>/<seconds>`` since ``started``."""
    count, seconds = totals.read()
    return f" gc={count - started[0]}/{seconds - started[1]:.3f}s"


def format_minute(started: tuple[int, float], now: tuple[int, float]) -> str:
    """`` gc=<collections>/<seconds>/<longest>`` between two readings; starts the next window's longest."""
    return f" gc={now[0] - started[0]}/{now[1] - started[1]:.3f}s/{totals.take_longest():.3f}s"
