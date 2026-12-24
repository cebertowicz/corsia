"""Pinning tests for the marked-image writer (#4146 slice 5a).

``image_regions._save`` must leave the target holding exactly the PNG bytes it
is given, at today's mode, keep a copy that is already there, leave no temporary
file when the write fails, and flush the file and its folder during the write.
Written against the unmodified code first: the success and keep-existing cases
pass before the move onto ``write_atomic``; the failure case fails there (the
fixed ``.png.partial`` file is left behind) and the flush case fails (nothing is
flushed), which is the proof the move fixed.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from doceditor import image_regions
from infra import fs_durability

posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX modes and folder flushes")

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4


@pytest.fixture
def umask_022():
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def _leftovers(folder: Path, keep: str) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir() if entry.name != keep)


def _plant_rename_failure(monkeypatch) -> None:
    def refuse(*_args, **_kwargs):
        raise OSError("planted rename failure")

    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(Path, "replace", refuse)


def _count_flushes(monkeypatch):
    """Record every os.fsync call (by inode) and every fsync_directory call."""
    flushed: list[int] = []
    folder_flushes: list[Path] = []
    real_fsync = os.fsync
    real_fsync_directory = fs_durability.fsync_directory

    def counting_fsync(fd: int):
        flushed.append(os.fstat(fd).st_ino)
        return real_fsync(fd)

    def counting_fsync_directory(path: Path):
        folder_flushes.append(path)
        return real_fsync_directory(path)

    monkeypatch.setattr(os, "fsync", counting_fsync)
    monkeypatch.setattr(fs_durability, "fsync_directory", counting_fsync_directory)
    return flushed, folder_flushes


@posix_only
def test_marked_image_save_keeps_its_bytes_and_mode(tmp_path, umask_022) -> None:
    tray = tmp_path / "tray"
    target = tray / "photo-0123456789abcdef.png"

    image_regions._save(PNG, target)

    assert target.read_bytes() == PNG
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert _leftovers(tray, target.name) == []


def test_marked_image_save_keeps_a_copy_that_is_already_there(tmp_path) -> None:
    target = tmp_path / "photo-0123456789abcdef.png"
    target.write_bytes(b"already here")

    image_regions._save(PNG, target)

    assert target.read_bytes() == b"already here"
    assert _leftovers(tmp_path, target.name) == []


def test_marked_image_failed_rename_leaves_no_target_and_no_temp(monkeypatch, tmp_path) -> None:
    tray = tmp_path / "tray"
    target = tray / "photo-0123456789abcdef.png"
    _plant_rename_failure(monkeypatch)

    with pytest.raises(OSError, match="planted rename failure"):
        image_regions._save(PNG, target)

    assert not target.exists()
    assert _leftovers(tray, target.name) == []


def test_marked_image_save_flushes_the_file_and_folder(monkeypatch, tmp_path) -> None:
    tray = tmp_path / "tray"
    target = tray / "photo-0123456789abcdef.png"
    flushed, folder_flushes = _count_flushes(monkeypatch)

    image_regions._save(PNG, target)

    assert target.stat().st_ino in flushed, "the file was never flushed"
    assert folder_flushes == [tray], "the folder was never flushed"
