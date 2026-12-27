"""Say why a test's Chrome ended while it was starting: its own last lines, and the system's crash report on a Mac.

The product sends Chrome's error output nowhere and logs only the exit status. A failed start on a CI machine leaves
nothing else to read, so the test's own failure message carries both.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from unittest import mock

from host_access import browser_chrome

REPORTS = Path.home() / "Library/Logs/DiagnosticReports"
# Seconds. The system writes the report after the process has ended; how long that takes wasn't measured. The look starts
# only once a test has already failed, so it can't stop or slow one that would pass.
WAIT = 10
LINES, FRAMES = 20, 12


async def explained(launch: Callable[[], Awaitable[Any]], log: Path) -> Any:
    """Run one start; if Chrome ended during it, raise the same error with the reason added."""
    began, spawn = time.time(), asyncio.create_subprocess_exec
    with log.open("wb") as errors:
        async def spawn_and_keep(*argv: Any, **options: Any) -> asyncio.subprocess.Process:
            return await spawn(*argv, **{**options, "stderr": errors})

        try:
            with mock.patch.object(asyncio, "create_subprocess_exec", spawn_and_keep):
                return await launch()
        except RuntimeError as exc:
            if browser_chrome.CHROME_EXITED not in str(exc):
                raise
            said = log.read_text(errors="replace").splitlines()[-LINES:] or ["nothing"]
            raise RuntimeError("\n".join([str(exc), "Chrome's own error output:", *said, await _report(began)])) from exc


async def _report(began: float) -> str:
    if sys.platform != "darwin":
        return "No crash report is looked for on this system."
    until = time.monotonic() + WAIT
    while time.monotonic() < until:
        try:
            # Listed, not globbed: a glob passes over a folder that may not be read as if it were empty.
            found = [path for path in REPORTS.iterdir() if path.match("Google Chrome*.ips")]
        except FileNotFoundError:
            found = []  # The system makes the folder with its first report.
        except OSError as exc:
            return f"Crash reports can't be read here: {exc.strerror}."
        for path in found:
            try:
                if path.stat().st_mtime >= began:
                    return summary(path.read_text())
            except (OSError, ValueError, LookupError, TypeError, AttributeError):
                continue  # Not finished yet, or not readable; the next look decides.
        await asyncio.sleep(0.5)
    return f"No readable crash report appeared within {WAIT} s."


def summary(report: str) -> str:
    """The exception, the reason and the crashed thread's top frames: library and function only, no paths."""
    crash = json.loads(report.split("\n", 1)[1])  # A one-line header comes first.
    images = crash["usedImages"]
    frames = crash["threads"][crash["faultingThread"]]["frames"][:FRAMES]
    return "\n".join([
        f"Crash report: exception {crash['exception'].get('type')} {crash['exception'].get('signal')}",
        f"Termination: {crash.get('termination', {}).get('indicator')}",
        f"Said by its libraries: {[line for lines in crash.get('asi', {}).values() for line in lines]}",
        *(f"  {images[frame['imageIndex']].get('name')} {frame.get('symbol', 'no function name')}" for frame in frames),
    ])
