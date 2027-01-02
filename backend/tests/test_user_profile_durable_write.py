"""Pinning tests for the staged user-profile write (#4146 slice 7).

The stage-now/publish-later shape is kept on purpose: this change adds only the
two flushes (the temp's bytes during staging, the folder's entries after the
rename). Written against the unmodified code first: the success and
publish-failure cases pass before the change; the flush cases record what the
site flushes today and fail where it does not, which is the proof the flushes
were added.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from infra import fs_durability, user_profile

PROFILE = user_profile.PROFILE_RELATIVE_PATH
_EMAIL_LINE = "- **Email:** ada@example.com"

posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX modes and folder flushes")


@pytest.fixture
def umask_022():
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def _plant_existing_profile(tmp_path: Path) -> tuple[Path, str]:
    """A profile with no email line, at mode 0o640, ready to be extended."""
    (tmp_path / "context").mkdir(exist_ok=True)
    target = tmp_path / PROFILE
    previous = user_profile.profile_text("Ada Lovelace", "America/Los_Angeles")
    target.write_text(previous, encoding="utf-8")
    os.chmod(target, 0o640)
    return target, previous


def _refuse_rename(*_args, **_kwargs):
    raise OSError("planted rename failure")


def _refuse_folder_flush(_path: Path):
    raise OSError("planted folder flush failure")


# ---- success: bytes and mode as today -----------------------------------------------------------


@posix_only
def test_new_profile_publishes_profile_text_at_today_mode(tmp_path, umask_022):
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    staged.publish()
    target = tmp_path / PROFILE
    assert target.read_text(encoding="utf-8") == user_profile.profile_text(
        "Ada Lovelace", "America/Los_Angeles", "ada@example.com"
    )
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~0o022
    assert sorted(entry.name for entry in (tmp_path / "context").iterdir()) == [PROFILE.name]


@posix_only
def test_extended_profile_keeps_its_mode(tmp_path):
    target, previous = _plant_existing_profile(tmp_path)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    assert staged is not None
    staged.publish()
    assert target.read_text(encoding="utf-8") == previous + _EMAIL_LINE + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert sorted(entry.name for entry in (tmp_path / "context").iterdir()) == [PROFILE.name]


# ---- failure: a planted rename failure changes nothing and leaves no temp ------------------------


def test_publish_rename_failure_keeps_target_and_leaves_no_temp(tmp_path, monkeypatch):
    target, previous = _plant_existing_profile(tmp_path)
    monkeypatch.setattr(os, "replace", _refuse_rename)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    with pytest.raises(OSError):
        staged.publish()
    staged.undo()
    assert target.read_text(encoding="utf-8") == previous
    assert sorted(entry.name for entry in (tmp_path / "context").iterdir()) == [PROFILE.name]


def test_publish_rename_failure_new_profile_stays_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "replace", _refuse_rename)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    with pytest.raises(OSError):
        staged.publish()
    staged.undo()
    assert not (tmp_path / PROFILE).exists()
    assert sorted(entry.name for entry in (tmp_path / "context").iterdir()) == []


# ---- flush counts: one file flush while staging, one folder flush while publishing ---------------


@posix_only
def test_staging_flushes_the_temp_once(tmp_path, monkeypatch):
    flushes: list[int] = []
    real_fsync = os.fsync

    def counting_fsync(fd):
        flushes.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting_fsync)
    user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    assert len(flushes) == 1, "staging must flush the temp's bytes once"


@posix_only
def test_publish_flushes_the_folder_once(tmp_path, monkeypatch):
    folder_flushes: list[Path] = []
    real_folder_flush = fs_durability.fsync_directory

    def counting_folder_flush(path: Path):
        folder_flushes.append(path)
        return real_folder_flush(path)

    monkeypatch.setattr(user_profile, "fsync_directory", counting_folder_flush, raising=False)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    staged.publish()
    assert folder_flushes == [tmp_path / "context"], "publish must flush the target's folder once"


# ---- a folder-flush failure after the rename: undo restores the previous state ------------------


@posix_only
def test_folder_flush_failure_after_rename_removes_new_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(user_profile, "fsync_directory", _refuse_folder_flush, raising=False)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    with pytest.raises(OSError):
        staged.publish()
    staged.undo()
    assert not (tmp_path / PROFILE).exists()
    assert sorted(entry.name for entry in (tmp_path / "context").iterdir()) == []


@posix_only
def test_folder_flush_failure_after_rename_restores_extended_profile(tmp_path, monkeypatch):
    target, previous = _plant_existing_profile(tmp_path)
    monkeypatch.setattr(user_profile, "fsync_directory", _refuse_folder_flush, raising=False)
    staged = user_profile.stage_user_profile(tmp_path, "Ada Lovelace", "America/Los_Angeles", "ada@example.com")
    with pytest.raises(OSError):
        staged.publish()
    staged.undo()
    assert target.read_text(encoding="utf-8") == previous