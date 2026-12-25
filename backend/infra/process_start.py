"""One read of when a process started, on a scale a system clock change doesn't move."""

from __future__ import annotations

from typing import Any


def start_time(process: Any) -> float:
    """When the process started, on a scale a system clock change doesn't move, unlike ``create_time()``.

    psutil compares two ``Process`` objects by this value but has no public name for it, and a
    record read after CORSIA restarts needs the value itself.
    """
    return process._proc.create_time(monotonic=True)
