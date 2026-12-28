"""Files a person picked in the pane go at startup once their backend has died, and when their copy fails."""
import asyncio
import errno
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException

import app_lifecycle
from api import browser as browser_api
from host_access import browser_copy_sweep, browser_executables, browser_file_chooser, browser_launch
from test_app_lifecycle_shutdown import _isolate_lifespan
from tests.test_browser_file_chooser_real import _FakeCdp, _upload, route, uploads  # noqa: F401 - fixtures, by name

FAILED = "The file couldn’t be attached. Try again."
_BACKEND = """
import asyncio, io, sys, time
from pathlib import Path
from host_access import browser_file_chooser as chooser, browser_launch
from tests.test_browser_file_chooser_real import _FakeCdp
browser_launch.profile_root = lambda: Path(sys.argv[1])
chooser.CdpClient = _FakeCdp
for thread in ("ended", "open"):
    chooser._waiting[thread] = {"pane": chooser.Chooser("c", "ws://page", 7, False)}
    asyncio.run(chooser.attach(thread, "c", [("id.pdf", io.BytesIO(b"1"))]))
chooser.session_ended("ended")
Path(sys.argv[2]).touch()
time.sleep(60)
"""


@pytest.fixture
def picks(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    folder = browser_executables.runtime_root() / "pane-uploads"
    folder.mkdir(mode=0o700)
    return folder


def test_a_killed_backends_picks_are_removed_only_after_it_ends(tmp_path, picks):
    ready, root = tmp_path / "ready", Path(browser_file_chooser.__file__).parents[1]
    backend = subprocess.Popen([sys.executable, "-c", _BACKEND, str(tmp_path / "private"), str(ready)],
                               env=os.environ | {"PYTHONPATH": str(root)})
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert backend.poll() is None and time.monotonic() < deadline, "the backend never attached its files"
            time.sleep(0.02)
        picked, = picks.rglob("id.pdf")  # The other chat's went when its session ended.
        assert browser_file_chooser.sweep_abandoned() == 0
        assert picked.is_file()
    finally:
        backend.kill()
        backend.wait(10)
    assert browser_file_chooser.sweep_abandoned() == 1
    assert picks.is_dir() and not any(picks.iterdir())


def test_the_sweep_touches_only_the_picks(tmp_path, picks):
    installed, elsewhere = picks.parent / "chrome-installed", tmp_path / "elsewhere"
    for folder in (installed, elsewhere, picks / "old"):
        folder.mkdir()
    (picks / "link").symlink_to(elsewhere, target_is_directory=True)
    assert browser_file_chooser.sweep_abandoned() == 1
    assert installed.is_dir() and elsewhere.is_dir() and not (picks / "old").exists()


def test_the_sweep_creates_nothing_where_no_browser_was_used(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    assert browser_file_chooser.sweep_abandoned() == 0
    assert not (tmp_path / "private").exists()


async def test_backend_startup_removes_abandoned_picks(picks, monkeypatch):
    _isolate_lifespan(monkeypatch)
    (picks / "old").mkdir()
    async with app_lifecycle.lifespan(FastAPI()):
        assert not (picks / "old").exists()


async def test_a_file_picked_while_the_sweep_runs_waits_for_it_and_stays(picks, monkeypatch):
    sweeping, finish, remove = threading.Event(), threading.Event(), shutil.rmtree

    def held(folder, **options):
        sweeping.set()
        finish.wait(10)
        remove(folder, **options)

    held.avoids_symlink_attacks = True
    monkeypatch.setattr(browser_copy_sweep.shutil, "rmtree", held)
    monkeypatch.setattr(browser_file_chooser, "CdpClient", _FakeCdp)
    waiting = {"thread-s": {"pane": browser_file_chooser.Chooser("c1", "ws://page", 7, False)}}
    monkeypatch.setattr(browser_file_chooser, "_waiting", waiting)
    (picks / "old").mkdir()
    sweep = asyncio.create_task(asyncio.to_thread(browser_file_chooser.sweep_abandoned))
    try:
        assert await asyncio.to_thread(sweeping.wait, 10)
        attach = asyncio.create_task(browser_file_chooser.attach("thread-s", "c1", [("id.pdf", io.BytesIO(b"1"))]))
        done, _ = await asyncio.wait({attach}, timeout=0.3)
        assert not done and not list(picks.rglob("id.pdf"))
    finally:
        finish.set()
    assert await sweep == 1 and await attach == ["id.pdf"]
    assert browser_file_chooser.sweep_abandoned() == 0
    assert [found.read_bytes() for found in picks.rglob("id.pdf")] == [b"1"] and not (picks / "old").exists()


class _FullDisk(io.BytesIO):
    """Gives some of the file, then fails as a copy to a full disk does."""

    def read(self, *_size):
        if self.tell():
            raise OSError(errno.ENOSPC, "No space left on device")
        return super().read(1)


async def test_a_copy_that_fails_leaves_nothing_and_the_field_can_be_tried_again(uploads, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser_file_chooser, "CdpClient", _FakeCdp)
    _FakeCdp.calls = []
    browser_file_chooser._waiting["thread-f"] = {"pane": browser_file_chooser.Chooser("c1", "ws://page", 7, True)}
    with pytest.raises(ValueError, match=FAILED):
        await browser_file_chooser.attach("thread-f", "c1", [("a.pdf", io.BytesIO(b"1")), ("b.pdf", _FullDisk(b"22"))])
    assert not list(uploads.rglob("upload-*")) and not _FakeCdp.calls
    assert await browser_file_chooser.attach("thread-f", "c1", [("a.pdf", io.BytesIO(b"1"))]) == ["a.pdf"]


async def test_the_attach_route_words_a_copy_that_fails(uploads, route, monkeypatch):  # noqa: F811
    browser_file_chooser._waiting["thread-r"] = {"pane": browser_file_chooser.Chooser("c1", "ws://page", 7, False)}
    full = _upload("a.pdf")
    full.file = _FullDisk(b"22")
    with pytest.raises(HTTPException) as error:
        await browser_api.attach_files("thread-r", "c1", [full], "Bearer valid")
    assert (error.value.status_code, error.value.detail) == (422, FAILED)
    assert [(action, fields["properties"]) for action, fields in route] == [("files_refused", {"status": 422})]
