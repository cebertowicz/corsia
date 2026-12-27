"""A real-Chrome test whose browser ended while starting says why."""
import asyncio
import json
import os
import sys

import pytest

from host_access import browser_chrome
from tests import chrome_start_report

REPORT = json.dumps({"app_name": "Google Chrome"}) + "\n" + json.dumps({
    "exception": {"type": "EXC_CRASH", "signal": "SIGABRT"},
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


async def test_a_start_that_ended_carries_chromes_output_and_the_crash_report(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome_start_report, "REPORTS", tmp_path)
    monkeypatch.setattr(chrome_start_report.sys, "platform", "darwin")
    (tmp_path / "Google Chrome-2026.ips").write_text(REPORT)
    monkeypatch.setattr(chrome_start_report.time, "time", lambda: 0.0)

    with pytest.raises(RuntimeError) as failed:
        await chrome_start_report.explained(_start(browser_chrome.CHROME_EXITED), tmp_path / "chrome.log")

    said = str(failed.value)
    assert said.startswith(browser_chrome.CHROME_EXITED)
    assert "first\nlast words" in said
    assert "exception EXC_CRASH SIGABRT" in said and "Abort trap: 6" in said and "abort() called" in said
    assert "libsystem_c.dylib abort" in said and "Google Chrome Framework no function name" in said
    assert "/usr/lib" not in said and "/Applications" not in said


@pytest.mark.parametrize("folder", [".", "not made yet"])
async def test_a_start_that_ended_without_a_report_says_so(tmp_path, monkeypatch, folder):
    monkeypatch.setattr(chrome_start_report, "REPORTS", tmp_path / folder)
    monkeypatch.setattr(chrome_start_report.sys, "platform", "darwin")
    monkeypatch.setattr(chrome_start_report, "WAIT", 0.1)
    (tmp_path / "Google Chrome-half.ips").write_text("{}\n{")

    with pytest.raises(RuntimeError, match="No readable crash report appeared"):
        await chrome_start_report.explained(_start(browser_chrome.CHROME_EXITED), tmp_path / "chrome.log")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a closed folder")
@pytest.mark.parametrize("shut", ["logs", "logs/reports"])
async def test_crash_reports_that_may_not_be_read_do_not_hide_what_chrome_said(tmp_path, monkeypatch, shut):
    closed = tmp_path / shut
    (tmp_path / "logs/reports").mkdir(parents=True)
    monkeypatch.setattr(chrome_start_report, "REPORTS", tmp_path / "logs/reports")
    monkeypatch.setattr(chrome_start_report.sys, "platform", "darwin")
    closed.chmod(0)
    try:
        with pytest.raises(RuntimeError) as failed:
            await chrome_start_report.explained(_start(browser_chrome.CHROME_EXITED), tmp_path / "chrome.log")
    finally:
        closed.chmod(0o700)

    said = str(failed.value)
    assert said.startswith(browser_chrome.CHROME_EXITED) and "first\nlast words" in said
    assert "Crash reports can't be read here" in said and str(tmp_path) not in said


async def test_another_failure_is_left_as_it_was(tmp_path):
    with pytest.raises(RuntimeError) as failed:
        await chrome_start_report.explained(_start(browser_chrome.CHROME_NOT_STARTED), tmp_path / "chrome.log")
    assert str(failed.value) == browser_chrome.CHROME_NOT_STARTED
