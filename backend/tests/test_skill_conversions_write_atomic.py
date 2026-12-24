"""The two skill converters' compare-then-write swap, pinned before and after the safe-write move.

Each ``_replace`` is met directly in a disposable folder: the bytes and mode it lands, what a
failed swap leaves behind, whether a changed target is refused with nothing left in the folder,
and whether the bytes reach the disk before the call returns.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from core import skill_data_conversion, skill_key_conversion
from infra import fs_durability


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


def test_data_replace_writes_the_bytes_with_the_given_mode(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    assert skill_data_conversion._replace(target, b"old bytes", b"new bytes", 0o600)
    assert target.read_bytes() == b"new bytes"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _names(tmp_path) == ["SKILL.md"]


def test_data_replace_failure_keeps_the_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"previous bytes")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        skill_data_conversion._replace(target, b"previous bytes", b"new bytes", 0o600)
    assert target.read_bytes() == b"previous bytes"
    assert _names(tmp_path) == ["SKILL.md"]


def test_data_replace_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    flushed = _count_flushes(monkeypatch)
    assert skill_data_conversion._replace(target, b"old bytes", b"new bytes", 0o600)
    assert target.stat().st_ino in flushed.files
    assert flushed.directories == [tmp_path]


def test_data_replace_refuses_when_the_target_changed(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"changed bytes")
    assert not skill_data_conversion._replace(target, b"old bytes", b"new bytes", 0o600)
    assert target.read_bytes() == b"changed bytes"
    assert _names(tmp_path) == ["SKILL.md"]


def test_data_replace_refuses_when_the_sidecar_appeared(tmp_path):
    sidecar = tmp_path / "corsia.yaml"
    sidecar.write_bytes(b"occupied")
    assert not skill_data_conversion._replace(sidecar, None, b"data: x\n", 0o600)
    assert sidecar.read_bytes() == b"occupied"
    assert _names(tmp_path) == ["corsia.yaml"]


def test_data_replace_keeps_a_0640_target_s_mode(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    target.chmod(0o640)
    assert skill_data_conversion._replace(target, b"old bytes", b"new bytes", 0o640)
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_key_replace_writes_the_bytes_with_the_file_s_mode(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    target.chmod(0o600)
    assert skill_key_conversion._replace(target, b"old bytes", b"new bytes")
    assert target.read_bytes() == b"new bytes"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _names(tmp_path) == ["SKILL.md"]


def test_key_replace_failure_keeps_the_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"previous bytes")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        skill_key_conversion._replace(target, b"previous bytes", b"new bytes")
    assert target.read_bytes() == b"previous bytes"
    assert _names(tmp_path) == ["SKILL.md"]


def test_key_replace_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    flushed = _count_flushes(monkeypatch)
    assert skill_key_conversion._replace(target, b"old bytes", b"new bytes")
    assert target.stat().st_ino in flushed.files
    assert flushed.directories == [tmp_path]


def test_key_replace_refuses_when_the_target_changed(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"changed bytes")
    assert not skill_key_conversion._replace(target, b"old bytes", b"new bytes")
    assert target.read_bytes() == b"changed bytes"
    assert _names(tmp_path) == ["SKILL.md"]


def test_key_replace_keeps_a_0640_target_s_mode(tmp_path):
    target = tmp_path / "SKILL.md"
    target.write_bytes(b"old bytes")
    target.chmod(0o640)
    assert skill_key_conversion._replace(target, b"old bytes", b"new bytes")
    assert target.read_bytes() == b"new bytes"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640