"""The orphan sweep's discovery rests on the lock real headless Chrome writes (macOS, real Chrome)."""
import os
import signal
import socket
import subprocess
import time

import psutil
import pytest

from host_access import browser_chrome, browser_executables, browser_orphan

CHROME = browser_executables.SYSTEM_CHROME

pytestmark = [
    pytest.mark.skipif(not CHROME.exists(), reason="Google Chrome is not installed"),
    pytest.mark.skipif(os.getloadavg()[0] > 32, reason="host load above 32: no real Chrome"),
]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_real_headless_chrome_writes_a_lock_the_sweep_reads(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    argv = browser_chrome.chrome_argv(str(CHROME), _free_port(), profile, headless=True, ua=None)
    chrome = subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        lock = profile / "SingletonLock"
        deadline = time.monotonic() + 30
        while not lock.is_symlink():
            assert chrome.poll() is None, "Chrome exited before writing its lock"
            assert time.monotonic() < deadline, "Chrome wrote no SingletonLock"
            time.sleep(0.2)
        assert browser_orphan._lock_holder(str(profile)) == chrome.pid
        process = psutil.Process(chrome.pid)
        assert browser_orphan._is_chrome_main(process)
        assert not browser_orphan._started_after_lock(process.create_time(), str(profile))
        assert browser_orphan._headless_mode(process, str(profile)) == browser_orphan._HEADLESS
    finally:
        if chrome.poll() is None:
            os.killpg(chrome.pid, signal.SIGKILL)
        chrome.wait(timeout=20)
