"""The three browser file writers: today's bytes, modes and cleanup, pinned before and after a move.

Each writer is checked the way a caller meets it: the record or the executable copy that lands,
what a failed write leaves behind, and whether the bytes reach the disk before the call returns.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from host_access import browser_executables as trusted, browser_identity as identity, browser_launch
from host_access import browser_owner_lock
from infra import fs_durability

RELEASE = b"fixture release bytes"
SESSION = "thread-alpha"
BIRTH = 1765.25
RECORD = b'{"pid": 4242, "birth": 1765.25, "profile": "/tmp/profile"}'


def _names(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def _refuse(*_args, **_kwargs):
    raise OSError("planted rename failure")


def _plant_rename_failure(monkeypatch) -> None:
    monkeypatch.setattr(os, "replace", _refuse)
    monkeypatch.setattr(Path, "replace", _refuse)


class _Flushes:
    def __init__(self) -> None:
        self.files: list[int] = []
        self.directories: list[Path] = []


def _count_flushes(monkeypatch) -> _Flushes:
    """Count file flushes by inode and folder flushes by path; the folder flush is counted, not run."""
    seen = _Flushes()
    real_fsync = os.fsync

    def count_file(descriptor):
        seen.files.append(os.fstat(descriptor).st_ino)
        return real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", count_file)
    monkeypatch.setattr(fs_durability, "fsync_directory", lambda path: seen.directories.append(Path(path)))
    return seen


@pytest.fixture
def pinned_native(tmp_path, monkeypatch):
    """A source that passes the pinned digest, with the runtime root inside ``tmp_path``."""
    source = tmp_path / "native"
    source.write_bytes(RELEASE)
    monkeypatch.setattr(trusted, "app_bundle_root", lambda: None)
    monkeypatch.setattr(
        trusted, "NATIVE_SHA256",
        {(trusted.platform.system(), trusted.platform.machine()): hashlib.sha256(RELEASE).hexdigest()})
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    return source


@pytest.fixture
def packaged_native(tmp_path, monkeypatch):
    """A fake signed app whose bundled native is the one ``private_native`` authenticates."""
    bundle = tmp_path / "Fork.app"
    contents = bundle / "Contents"
    source = contents / "Resources/bin/agent-browser"
    source.parent.mkdir(parents=True)
    source.write_bytes(RELEASE)
    (contents / "MacOS").mkdir()
    main = contents / "MacOS/Fork"
    main.write_bytes(b"main fixture")
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Fork"}))

    def codesign(argv, **kwargs):
        if "--display" in argv:
            return SimpleNamespace(returncode=0, stderr="TeamIdentifier=FORK123456\n")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(trusted, "app_bundle_root", lambda: bundle)
    monkeypatch.setattr(browser_launch, "profile_root", lambda: tmp_path / "private")
    monkeypatch.setattr(trusted.subprocess, "run", codesign)
    return source


def test_record_chrome_writes_today_s_bytes_and_mode(tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    browser_owner_lock.record_chrome(directory, SESSION, 4242, BIRTH, "/tmp/profile")
    target = directory / f"{SESSION}.chrome"
    assert target.read_bytes() == RECORD
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _names(directory) == [f"{SESSION}.chrome"]


def test_record_chrome_failure_keeps_the_previous_record(tmp_path, monkeypatch):
    directory = tmp_path / "session"
    directory.mkdir()
    target = directory / f"{SESSION}.chrome"
    target.write_bytes(b"previous record")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        browser_owner_lock.record_chrome(directory, SESSION, 4242, BIRTH, "/tmp/profile")
    assert target.read_bytes() == b"previous record"
    assert _names(directory) == [f"{SESSION}.chrome"]


def test_record_chrome_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    directory = tmp_path / "session"
    directory.mkdir()
    flushed = _count_flushes(monkeypatch)
    browser_owner_lock.record_chrome(directory, SESSION, 4242, BIRTH, "/tmp/profile")
    target = directory / f"{SESSION}.chrome"
    assert target.stat().st_ino in flushed.files
    assert flushed.directories == [directory]


def test_private_native_copy_keeps_today_s_bytes_and_mode(pinned_native):
    copied = Path(trusted.private_native(str(pinned_native)))
    assert copied.read_bytes() == RELEASE
    assert stat.S_IMODE(copied.stat().st_mode) == 0o700
    assert _names(trusted.runtime_root()) == [copied.name]


def test_private_native_failure_keeps_the_previous_copy(pinned_native, monkeypatch):
    root = trusted.runtime_root()
    expected = trusted.NATIVE_SHA256[(trusted.platform.system(), trusted.platform.machine())]
    stale = root / f"agent-browser-{expected}"
    stale.write_bytes(b"stale private copy")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        trusted.private_native(str(pinned_native))
    assert stale.read_bytes() == b"stale private copy"
    assert _names(root) == [stale.name]


def test_private_native_flushes_the_file_and_its_folder(pinned_native, monkeypatch):
    flushed = _count_flushes(monkeypatch)
    copied = Path(trusted.private_native(str(pinned_native)))
    assert copied.stat().st_ino in flushed.files
    assert flushed.directories == [trusted.runtime_root()]


def test_packaged_native_copy_keeps_today_s_bytes_and_mode(packaged_native):
    copied = Path(trusted.private_native(str(packaged_native)))
    assert copied.read_bytes() == RELEASE
    assert stat.S_IMODE(copied.stat().st_mode) == 0o700
    assert _names(trusted.runtime_root()) == [copied.name]


def test_packaged_native_failure_removes_the_copy_and_no_temp(packaged_native, monkeypatch):
    _plant_rename_failure(monkeypatch)
    with pytest.raises(identity.BrowserIdentityError, match="signature could not be verified"):
        trusted.private_native(str(packaged_native))
    assert _names(trusted.runtime_root()) == []


def test_packaged_native_flushes_the_file_and_its_folder(packaged_native, monkeypatch):
    flushed = _count_flushes(monkeypatch)
    copied = Path(trusted.private_native(str(packaged_native)))
    assert copied.stat().st_ino in flushed.files
    assert flushed.directories == [trusted.runtime_root()]