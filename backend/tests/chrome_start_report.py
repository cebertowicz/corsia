"""Say why a test's Chrome ended while it was starting: its own error output, and the system's crash report on a Mac.

The product sends Chrome's error output nowhere and logs only the exit status. A failed start on a CI machine leaves
nothing else to read, so the test's own failure message carries that output. The system writes a crash report after the
process has ended, so reports are read once, when the whole test run is over, and printed in its summary.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from unittest import mock

import pytest

REPORTS = Path.home() / "Library/Logs/DiagnosticReports"
ENDED: list[tuple[int, float]] = []  # each Chrome of this run that ended while starting: its process id, when its start began


async def explained(launch: Callable[[], Awaitable[Any]], log: Path) -> Any:
    """Run one start; if Chrome ended during it, raise the same error with Chrome's own output added."""
    from host_access import browser_chrome  # here, so that conftest.py loads no product code before a test asks for it
    began, spawn, started = time.time(), asyncio.create_subprocess_exec, []
    with log.open("wb") as errors:
        async def spawn_and_keep(*argv: Any, **options: Any) -> asyncio.subprocess.Process:
            child = await spawn(*argv, **{**options, "stderr": errors})
            started.append(child.pid)
            return child

        try:
            with mock.patch.object(asyncio, "create_subprocess_exec", spawn_and_keep):
                return await launch()
        except RuntimeError as exc:
            if browser_chrome.CHROME_EXITED not in str(exc):
                raise
            ENDED.extend((pid, began) for pid in started)
            said = log.read_text(errors="replace").strip() or "nothing"
            raise RuntimeError(f"{exc}\nProcess {started}. Any crash report is in the summary at the end of this test run.\n"
                               f"Chrome's own error output:\n{said}") from exc


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Printed only when a Chrome ended while starting; conftest.py hands this to pytest."""
    if ENDED:
        terminalreporter.section("Chrome that ended while starting")
        for pid, began in ENDED:
            terminalreporter.line(f"Process {pid}: {crash_report(pid, began)}")


def crash_report(pid: int, began: float) -> str:
    """What the system's crash report for this process says. Chrome's helpers and any other Chrome have reports too."""
    if sys.platform != "darwin":
        return "no crash report is looked for on this system."
    try:
        # Listed, not globbed: a glob passes over a folder that may not be read as if it were empty.
        found = [path for path in REPORTS.iterdir() if path.match("Google Chrome*.ips")]
    except FileNotFoundError:
        found = []  # The system makes the folder with its first report.
    except OSError as exc:
        return f"crash reports can't be read here: {exc.strerror}."
    unread = 0
    for path in found:
        try:
            if path.stat().st_mtime < began:
                continue  # Process ids are used again, so an old report can carry this one.
            crash = json.loads(path.read_text().split("\n", 1)[1])  # A one-line header comes first.
            if crash["pid"] == pid:
                return summary(crash)
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            unread += 1
    return f"no crash report by the end of this run; {unread} written since its start couldn't be read."


def summary(crash: dict[str, Any]) -> str:
    """The exception, the reason and the crashed thread's frames: library and function only, no paths."""
    images = crash["usedImages"]
    frames = crash["threads"][crash["faultingThread"]]["frames"]
    return "\n".join([
        f"exception {crash['exception'].get('type')} {crash['exception'].get('signal')}",
        f"Termination: {crash.get('termination', {}).get('indicator')}",
        f"Said by its libraries: {[line for lines in crash.get('asi', {}).values() for line in lines]}",
        *(f"  {images[frame['imageIndex']].get('name')} {frame.get('symbol', 'no function name')}" for frame in frames),
    ])
