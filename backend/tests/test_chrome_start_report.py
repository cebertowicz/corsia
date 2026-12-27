"""A real-Chrome test whose browser ended while starting says why."""
import asyncio
import json
import os
import sys

import pytest

from host_access import browser_chrome
from tests import chrome_start_report

PID = 4242


@pytest.fixture(autouse=True)
def reports(tmp_path, monkeypatch):
    """A Mac with its own folder of crash reports, and nothing noted for the real run's summary."""
    folder = tmp_path / "logs/reports"
    folder.mkdir(parents=True)
    monkeypatch.setattr(chrome_start_report, "REPORTS", folder)
    monkeypatch.setattr(chrome_start_report, "ENDED", [])
    monkeypatch.setattr(chrome_start_report.sys, "platform", "darwin")
    return folder


def _report(pid: int, signal: str = "SIGABRT") -> str:
    return json.dumps({"app_name": "Google Chrome"}) + "\n" + json.dumps({
        "pid": pid,
        "exception": {"type": "EXC_CRASH", "signal": signal},
        "termination": {"indicator": "Abort trap: 6"},
        "asi": {"libsystem_c.dylib": ["abort() called"]},
        "faultingThread": 1,
        "threads": [{"frames": []}, {"frames": [{"imageIndex": 0, "symbol": "abort"}, {"imageIndex": 1}]}],
        "usedImages": [{"name": "libsystem_c.dylib", "path": "/usr/lib/libsystem_c.dylib"},
                       {"name": "Google Chrome Framework", "path": "/Applications/x"}],
    })


def _start(error: str):
    async def launch():
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys; sys.stderr.write('first\\nlast words\\n')",
            stderr=asyncio.subprocess.DEVNULL)
        await child.wait()
        raise RuntimeError(error)
    return launch


class _Summary:
    def __init__(self):
        self.lines = []
        self.section = self.line = self.lines.append


async def test_a_start_that_ended_carries_chromes_output_and_its_report_ends_the_run(tmp_path, reports):
    with pytest.raises(RuntimeError) as failed:
        await chrome_start_report.explained(_start(browser_chrome.CHROME_EXITED), tmp_path / "chrome.log")

    [(pid, _began)] = chrome_start_report.ENDED
    said = str(failed.value)
    assert said.startswith(browser_chrome.CHROME_EXITED) and "first\nlast words" in said and str(pid) in said
    (reports / "Google Chrome-2026.ips").write_text(_report(pid))  # written after the test has failed
    printed = _Summary()
    chrome_start_report.pytest_terminal_summary(printed)
    assert f"Process {pid}: exception EXC_CRASH SIGABRT" in printed.lines[1]


def test_a_report_gives_the_reason_and_no_paths(reports):
    (reports / "Google Chrome-2026.ips").write_text(_report(PID))
    said = chrome_start_report.crash_report(PID, 0.0)
    assert "exception EXC_CRASH SIGABRT" in said and "Abort trap: 6" in said and "abort() called" in said
    assert "libsystem_c.dylib abort" in said and "Google Chrome Framework no function name" in said
    assert "/usr/lib" not in said and "/Applications" not in said


def test_only_the_report_of_the_chrome_that_ended_is_used(reports):
    (reports / "Google Chrome Helper (GPU)-2026.ips").write_text(_report(PID + 1, "SIGSEGV"))
    (reports / "Google Chrome-2026-other.ips").write_text(_report(PID + 2, "SIGBUS"))
    assert "no crash report by the end of this run; 0 " in chrome_start_report.crash_report(PID, 0.0)

    (reports / "Google Chrome-2026-own.ips").write_text(_report(PID))
    assert "SIGABRT" in chrome_start_report.crash_report(PID, 0.0)


def test_an_old_report_with_the_same_process_id_is_not_used(reports):
    old = reports / "Google Chrome-2025.ips"
    old.write_text(_report(PID))
    os.utime(old, (100, 100))
    assert "SIGABRT" in chrome_start_report.crash_report(PID, 99.0)
    assert "no crash report by the end of this run; 0 " in chrome_start_report.crash_report(PID, 101.0)


@pytest.mark.parametrize("folder", [".", "not made yet"])
def test_no_readable_report_is_said(reports, monkeypatch, folder):
    monkeypatch.setattr(chrome_start_report, "REPORTS", reports / folder)
    (reports / "Google Chrome-half.ips").write_text("{}\n{")
    unread = 1 if folder == "." else 0
    assert f"no crash report by the end of this run; {unread} " in chrome_start_report.crash_report(PID, 0.0)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a closed folder")
@pytest.mark.parametrize("shut", ["logs", "logs/reports"])
def test_crash_reports_that_may_not_be_read_are_said(tmp_path, shut):
    closed = tmp_path / shut
    closed.chmod(0)
    try:
        said = chrome_start_report.crash_report(PID, 0.0)
    finally:
        closed.chmod(0o700)
    assert "crash reports can't be read here" in said and str(tmp_path) not in said


async def test_another_failure_is_left_as_it_was(tmp_path):
    with pytest.raises(RuntimeError) as failed:
        await chrome_start_report.explained(_start(browser_chrome.CHROME_NOT_STARTED), tmp_path / "chrome.log")
    assert str(failed.value) == browser_chrome.CHROME_NOT_STARTED
    printed = _Summary()
    chrome_start_report.pytest_terminal_summary(printed)
    assert chrome_start_report.ENDED == [] and printed.lines == []
