"""One read of when a process started, on a scale a system clock change doesn't move."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any


def start_time(process: Any) -> float:
    """When the process started, on a scale a system clock change doesn't move, unlike ``create_time()``.

    psutil compares two ``Process`` objects by this value but has no public name for it, and a
    record read after CORSIA restarts needs the value itself. On Linux it counts from boot, so a
    record that can outlive a reboot also needs ``boot_id()``.
    """
    return process._proc.create_time(monotonic=True)


def boot_id() -> str:
    """The kernel's own name for the boot a Linux start time counts from; empty on macOS, where it is absolute."""
    if sys.platform != "linux":
        return ""
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
