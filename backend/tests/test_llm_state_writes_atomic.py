"""Pinning tests for the four local-model state writers (#4146 slice 2).

Each writer must leave the target holding exactly the bytes it serializes, at
today's mode, with no temporary file left behind when the write fails, and the
file and its folder flushed during the write. Written against the unmodified
code first: the success and failure cases pass before the move onto
``write_atomic``; the flush cases record what each site flushes today and fail
where it does not, which is the proof the move fixed.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from infra import fs_durability
from llm import local_downloads, local_model, local_setup_operation, public_model_catalog
from llm.local_model import LocalModel, to_record

posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX modes and folder flushes")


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


def _model() -> LocalModel:
    return LocalModel("Jundot/Qwen3.8-27B-oQ4e", 1_000_000, 32_768, "Qwen 3.8 27B")


def _operation() -> local_setup_operation.Operation:
    return local_setup_operation.Operation(
        "Jundot/Qwen3.8-27B-oQ4e", 1_000_000, 32_768, "setup",
        task_id="task-1", onboarding=True, flight_id="fixed-flight",
    )


# ---- public_model_catalog._write_cached --------------------------------------------------------

@posix_only
def test_catalog_cache_write_keeps_its_bytes_and_mode(monkeypatch, tmp_path) -> None:
    target = tmp_path / "models-dev-api.cache"
    monkeypatch.setattr(public_model_catalog, "_cache_path", lambda: target)

    public_model_catalog._write_cached('{"models-dev": {"api": "https://models.dev/api"}}', "  v1  ")

    assert target.read_bytes() == b'v1\n{"models-dev": {"api": "https://models.dev/api"}}'
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _leftovers(tmp_path, target.name) == []


def test_catalog_cache_failed_rename_keeps_the_old_bytes_and_no_temp(monkeypatch, tmp_path) -> None:
    target = tmp_path / "models-dev-api.cache"
    target.write_bytes(b"old")
    monkeypatch.setattr(public_model_catalog, "_cache_path", lambda: target)
    _plant_rename_failure(monkeypatch)

    with pytest.raises(OSError, match="planted rename failure"):
        public_model_catalog._write_cached('{"a": 1}', "v2")

    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, target.name) == []


def test_catalog_cache_write_flushes_the_file_and_folder(monkeypatch, tmp_path) -> None:
    target = tmp_path / "models-dev-api.cache"
    monkeypatch.setattr(public_model_catalog, "_cache_path", lambda: target)
    flushed, folder_flushes = _count_flushes(monkeypatch)

    public_model_catalog._write_cached('{"a": 1}', "v1")

    assert target.stat().st_ino in flushed, "the file was never flushed"
    assert folder_flushes == [tmp_path], "the folder was never flushed"


# ---- local_setup_operation.write ------------------------------------------------------------------

@posix_only
def test_setup_operation_write_keeps_its_bytes_and_mode(monkeypatch, tmp_path, umask_022) -> None:
    target = tmp_path / local_setup_operation._RECORD_NAME
    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path)
    operation = _operation()

    local_setup_operation.write(operation)

    expected = json.dumps({
        "model": to_record(operation.model), "kind": "setup", "task_id": "task-1",
        "onboarding": True, "flight_id": "fixed-flight", "result": None,
        "downloaded": False, "notified": False, "own_download": None,
    }, sort_keys=True).encode("utf-8")
    assert target.read_bytes() == expected
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert _leftovers(tmp_path, target.name) == []


def test_setup_operation_failed_rename_keeps_the_old_bytes_and_no_temp(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_setup_operation._RECORD_NAME
    target.write_bytes(b"old")
    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path)
    _plant_rename_failure(monkeypatch)

    with pytest.raises(OSError, match="planted rename failure"):
        local_setup_operation.write(_operation())

    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, target.name) == []


def test_setup_operation_write_flushes_the_file_and_folder(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_setup_operation._RECORD_NAME
    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path)
    flushed, folder_flushes = _count_flushes(monkeypatch)

    local_setup_operation.write(_operation())

    assert target.stat().st_ino in flushed, "the file was never flushed"
    assert folder_flushes == [tmp_path], "the folder was never flushed"


# ---- local_downloads._write_raw -------------------------------------------------------------------

@posix_only
def test_settings_downloads_write_keeps_its_bytes_and_mode(monkeypatch, tmp_path, umask_022) -> None:
    target = tmp_path / local_downloads._RECORD_NAME
    monkeypatch.setattr(local_downloads, "_path", lambda: target)
    values = {"b-model": {"status": "available", "speed": 52.0}, "a-model": {"status": "failed", "detail": "x"}}

    local_downloads._write_raw(values)

    assert target.read_bytes() == json.dumps(values, sort_keys=True).encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert _leftovers(tmp_path, target.name) == []


def test_settings_downloads_failed_rename_keeps_the_old_bytes_and_no_temp(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_downloads._RECORD_NAME
    target.write_bytes(b"old")
    monkeypatch.setattr(local_downloads, "_path", lambda: target)
    _plant_rename_failure(monkeypatch)

    with pytest.raises(OSError, match="planted rename failure"):
        local_downloads._write_raw({"a-model": {"status": "available"}})

    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, target.name) == []


def test_settings_downloads_write_flushes_the_file_and_folder(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_downloads._RECORD_NAME
    monkeypatch.setattr(local_downloads, "_path", lambda: target)
    flushed, folder_flushes = _count_flushes(monkeypatch)

    local_downloads._write_raw({"a-model": {"status": "available"}})

    assert target.stat().st_ino in flushed, "the file was never flushed"
    assert folder_flushes == [tmp_path], "the folder was never flushed"


# ---- local_model.record_set_up ---------------------------------------------------------------------

@posix_only
def test_setup_record_write_keeps_its_bytes_and_mode(monkeypatch, tmp_path, umask_022) -> None:
    target = tmp_path / local_model._RECORD_NAME
    monkeypatch.setattr(local_model, "_record_path", lambda: target)
    model = _model()

    local_model.record_set_up(model)

    assert target.read_bytes() == json.dumps(to_record(model), sort_keys=True).encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert _leftovers(tmp_path, target.name) == []


def test_setup_record_failed_rename_keeps_the_old_bytes_and_no_temp(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_model._RECORD_NAME
    target.write_bytes(b"old")
    monkeypatch.setattr(local_model, "_record_path", lambda: target)
    _plant_rename_failure(monkeypatch)

    with pytest.raises(OSError, match="planted rename failure"):
        local_model.record_set_up(_model())

    assert target.read_bytes() == b"old"
    assert _leftovers(tmp_path, target.name) == []


def test_setup_record_write_flushes_the_file_and_folder(monkeypatch, tmp_path) -> None:
    target = tmp_path / local_model._RECORD_NAME
    monkeypatch.setattr(local_model, "_record_path", lambda: target)
    flushed, folder_flushes = _count_flushes(monkeypatch)

    local_model.record_set_up(_model())

    assert target.stat().st_ino in flushed, "the file was never flushed"
    assert folder_flushes == [tmp_path], "the folder was never flushed"