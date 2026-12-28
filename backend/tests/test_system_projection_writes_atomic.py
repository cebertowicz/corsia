"""The System projection writer: today's bytes, mode and durability, pinned before and after a move.

One site: ``core.system_projection._atomic_write``, met both directly and through
``ensure_system_projection``. Each test checks the bytes and mode that land, what a failed
rename leaves behind, and whether the bytes reach the disk before the call returns.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from core.system_projection import _atomic_write, ensure_system_projection
from infra import fs_durability
from infra.system_package import system_package_dir


RAW = b"projection bytes\n"


def _names(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def _refuse(*_args, **_kwargs):
    raise OSError("planted rename failure")


def test_atomic_write_keeps_today_s_bytes_and_mode(tmp_path):
    folder = tmp_path / "projection"
    folder.mkdir()
    target = folder / "SKILL.md"
    _atomic_write(target, RAW)
    assert target.read_bytes() == RAW
    assert stat.S_IMODE(target.stat().st_mode) == 0o444
    assert _names(folder) == ["SKILL.md"]


def test_projection_success_writes_read_only_files(tmp_path):
    projection = ensure_system_projection(tmp_path)
    assert projection is not None
    target = projection / "skills" / "github" / "SKILL.md"
    source = (system_package_dir() / "skills" / "github" / "SKILL.md").read_bytes()
    assert target.read_bytes() == source
    assert stat.S_IMODE(target.stat().st_mode) == 0o444
    manifest = projection / "MANIFEST.json"
    assert manifest.read_bytes() == (system_package_dir() / "MANIFEST.json").read_bytes()
    assert stat.S_IMODE(manifest.stat().st_mode) == 0o444


def test_failed_rename_keeps_the_previous_file_and_no_temp(tmp_path, monkeypatch):
    folder = tmp_path / "projection"
    folder.mkdir()
    target = folder / "SKILL.md"
    target.write_bytes(b"previous projection")
    monkeypatch.setattr(os, "replace", _refuse)
    with pytest.raises(OSError, match="planted rename failure"):
        _atomic_write(target, RAW)
    assert target.read_bytes() == b"previous projection"
    assert _names(folder) == ["SKILL.md"]


def test_one_write_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    folder = tmp_path / "projection"
    folder.mkdir()
    target = folder / "SKILL.md"
    flushed_files: list[int] = []
    flushed_dirs: list[Path] = []
    real_fsync = os.fsync

    def count_file(descriptor):
        flushed_files.append(os.fstat(descriptor).st_ino)
        return real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", count_file)
    monkeypatch.setattr(
        fs_durability, "fsync_directory", lambda path: flushed_dirs.append(Path(path))
    )
    _atomic_write(target, RAW)
    assert target.stat().st_ino in flushed_files
    assert flushed_dirs == [folder]
