"""Startup removes Chrome downloads a killed backend left, and never one still being written."""
import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI

import app_lifecycle
from host_access import browser_cli, browser_download, browser_executables, browser_identity, browser_launch
from host_access.browser_copy_sweep import lock_folder
from test_app_lifecycle_shutdown import _isolate_lifespan

_BACKEND = """
import asyncio, sys
from pathlib import Path
from host_access import browser_download, browser_launch
browser_launch.profile_root = lambda: Path(sys.argv[1])
asyncio.run(browser_download.install(sys.argv[2], Path(sys.argv[3])))
"""


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    return browser_executables.runtime_root()


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o700)
    return str(path)


def _until(check, message: str):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError(message)


def test_a_killed_backends_download_is_removed_only_after_its_installer_ends(tmp_path, private):
    native = _script(tmp_path / "native", 'echo $$ > "$HOME/pid"\nexec sleep 60\n')
    finished = private / "chrome-installed"
    finished.mkdir()
    backend = subprocess.Popen(
        [sys.executable, "-c", _BACKEND, str(tmp_path / "private"), native, str(tmp_path)],
        env=os.environ | {"PYTHONPATH": str(Path(browser_download.__file__).parents[1])},
    )
    installer = 0
    try:
        pid_file = _until(lambda: next((p for p in private.glob("chrome-home-*/pid") if p.read_text().strip()), None),
                          "the installer never started")
        installer, home = int(pid_file.read_text()), pid_file.parent
        finished.mkdir(exist_ok=True)  # The real install discards an unmarked one first.
        assert browser_download.sweep_abandoned() == 0  # Both processes alive.
        backend.kill()
        backend.wait(10)
        os.kill(installer, 0)
        assert browser_download.sweep_abandoned() == 0  # The installer outlived its backend.
        assert home.is_dir()
        os.kill(installer, signal.SIGKILL)
        assert _until(browser_download.sweep_abandoned, "the abandoned download was never removed") == 1
        assert not home.exists() and finished.is_dir()
    finally:
        if backend.poll() is None:
            backend.kill()
            backend.wait(10)
        if installer:
            try:
                os.kill(installer, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_a_running_download_holds_off_the_sweep(private):
    home = private / "chrome-home-new"
    home.mkdir()
    guard = lock_folder(private, exclusive=False)
    try:
        assert browser_download.sweep_abandoned() == 0
        assert home.is_dir()
    finally:
        os.close(guard)
    assert browser_download.sweep_abandoned() == 1


def test_the_sweep_touches_only_real_download_folders(tmp_path, private):
    kept = [private / "chrome-installed", private / "chrome-copy-1", tmp_path / "elsewhere"]
    for folder in kept:
        folder.mkdir()
    (private / "chrome-home-link").symlink_to(kept[-1], target_is_directory=True)
    (private / "chrome-home-old").mkdir()
    assert browser_download.sweep_abandoned() == 1
    assert all(folder.is_dir() for folder in kept)
    assert (private / "chrome-home-link").is_symlink() and not (private / "chrome-home-old").exists()


def test_the_sweep_creates_nothing_where_no_browser_was_used(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    assert browser_download.sweep_abandoned() == 0
    assert not (tmp_path / "private").exists()


async def test_waiting_for_a_sweep_does_not_stop_the_event_loop(tmp_path, private):
    native = _script(tmp_path / "native", "exit 1\n")
    sweeping = threading.Timer(1, os.close, [lock_folder(private, exclusive=True)])
    sweeping.start()
    download = asyncio.create_task(browser_download.install(native, tmp_path))
    await asyncio.sleep(0.05)
    assert sweeping.is_alive(), "the event loop stood still until the sweep ended"
    assert not list(private.glob("chrome-home-*"))
    with pytest.raises(browser_identity.BrowserIdentityError):
        await download


async def test_an_installer_that_starts_late_still_holds_the_lock(tmp_path, private, monkeypatch):
    """The spawn can finish after ``install`` has already failed on its timeout."""
    native = _script(tmp_path / "native", "exec sleep 60\n")
    release, spawned = asyncio.Event(), []
    original = asyncio.create_subprocess_exec

    async def late(*args, **kwargs):
        await release.wait()
        process = await original(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", late)
    monkeypatch.setattr(browser_cli, "CHROME_INSTALL_TIMEOUT", 0.05)
    with pytest.raises(browser_identity.BrowserIdentityError):
        await browser_download.install(native, tmp_path)
    home, = private.glob("chrome-home-*")
    assert browser_download.sweep_abandoned() == 0 and home.is_dir()
    pending = list(browser_cli._PENDING_CLIENTS)
    release.set()
    await asyncio.gather(*pending)
    await asyncio.sleep(0)  # Deliver the settlement callback.
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert not home.exists()


@pytest.mark.parametrize("ending", ["finished", "failed", "cancelled"])
async def test_every_ending_releases_the_lock(tmp_path, private, monkeypatch, ending):
    locks = []

    async def install(argv, *, home, pass_fds, **kwargs):
        locks.extend(pass_fds)
        os.fstat(pass_fds[0])
        if ending == "cancelled":
            raise browser_cli.CommandCancelled(browser_cli.CommandResult(-1, "", "", completion="interrupted"))
        if ending == "finished":
            chrome = home / ".agent-browser/browsers/chrome-1/Chrome.app/Contents/MacOS/Google Chrome for Testing"
            chrome.parent.mkdir(parents=True)
            chrome.write_bytes(b"fixture")
        return browser_cli.CommandResult(0, "", "")

    monkeypatch.setattr(browser_cli, "invoke", install)
    if ending == "finished":
        await browser_download.install("native", tmp_path)
    else:
        with pytest.raises((browser_identity.BrowserIdentityError, browser_cli.CommandCancelled)):
            await browser_download.install("native", tmp_path)
    assert not list(private.glob("chrome-home-*"))
    os.close(lock_folder(private, exclusive=True, nonblocking=True))
    with pytest.raises(OSError):
        os.fstat(locks[0])


async def test_backend_startup_removes_an_abandoned_download(private, monkeypatch):
    _isolate_lifespan(monkeypatch)
    (private / "chrome-home-old").mkdir()
    async with app_lifecycle.lifespan(FastAPI()):
        assert not (private / "chrome-home-old").exists()
