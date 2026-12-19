"""The shared atomic writer: a sibling temp created new, flushed, renamed over the target, cleaned up."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from infra import fs_durability
from infra.fs_durability import publish, stage_beside, write_atomic

posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX modes and folder flushes")


def _leftovers(folder: Path, name: str) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir() if entry.name != name)


@pytest.fixture
def umask_022():
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def test_write_atomic_replaces_and_leaves_nothing_beside(tmp_path):
    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    write_atomic(target, b"new")
    assert target.read_bytes() == b"new"
    assert _leftovers(tmp_path, "state.json") == []


def test_stage_is_a_sibling_and_target_is_unchanged_until_publish(tmp_path):
    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    staged = stage_beside(target, b"new")
    assert staged.parent == tmp_path and staged.name.startswith(".state.json.") and staged.name.endswith(".tmp")
    assert target.read_bytes() == b"old"
    publish(staged, target)
    assert target.read_bytes() == b"new" and not staged.exists()


def test_existing_temp_name_is_refused_and_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_durability, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    target = tmp_path / "state.json"
    squatter = tmp_path / ".state.json.fixed.tmp"
    squatter.write_bytes(b"someone else's")
    with pytest.raises(FileExistsError):
        write_atomic(target, b"new")
    assert squatter.read_bytes() == b"someone else's"
    assert not target.exists()


@posix_only
def test_mode_none_follows_the_umask(tmp_path, umask_022):
    target = tmp_path / "plain.txt"
    write_atomic(target, b"x")
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o700, 0o444])
def test_explicit_mode_is_exact(tmp_path, umask_022, mode):
    target = tmp_path / "file"
    write_atomic(target, b"x", mode=mode)
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert target.read_bytes() == b"x"


@posix_only
def test_keep_mode_copies_the_target_and_falls_back(tmp_path, umask_022):
    target = tmp_path / "tool"
    target.write_bytes(b"old")
    target.chmod(0o750)
    write_atomic(target, b"new", mode=0o600, keep_mode=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o750
    absent = tmp_path / "absent"
    write_atomic(absent, b"new", mode=0o600, keep_mode=True)
    assert stat.S_IMODE(absent.stat().st_mode) == 0o600


@posix_only
def test_file_and_folder_are_flushed(tmp_path, monkeypatch):
    flushed: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (flushed.append(os.fstat(fd).st_ino), real_fsync(fd))[1])
    target = tmp_path / "state.json"
    write_atomic(target, b"new")
    assert target.stat().st_ino in flushed
    assert tmp_path.stat().st_ino in flushed


def test_failed_rename_leaves_target_and_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_bytes(b"old")

    def refuse(*_args, **_kwargs):
        raise OSError("planted rename failure")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="planted rename failure"):
        write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, "state.json") == []


def test_failed_file_flush_leaves_target_and_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_bytes(b"old")

    def refuse(_fd):
        raise OSError("planted file flush failure")

    monkeypatch.setattr(os, "fsync", refuse)
    with pytest.raises(OSError, match="planted file flush failure"):
        write_atomic(target, b"new")
    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, "state.json") == []


def test_failed_folder_flush_after_rename_is_raised_with_new_bytes_in_place(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_bytes(b"old")

    def refuse(_path):
        raise OSError("planted folder flush failure")

    monkeypatch.setattr(fs_durability, "fsync_directory", refuse)
    with pytest.raises(OSError, match="planted folder flush failure"):
        write_atomic(target, b"new")
    assert target.read_bytes() == b"new"
    assert _leftovers(tmp_path, "state.json") == []


def test_compare_then_discard_leaves_target_and_no_temp(tmp_path):
    target = tmp_path / "skill.md"
    target.write_bytes(b"changed by someone else")
    staged = stage_beside(target, b"converted")
    if target.read_bytes() != b"as read":
        staged.unlink()
    assert target.read_bytes() == b"changed by someone else"
    assert _leftovers(tmp_path, "skill.md") == []
