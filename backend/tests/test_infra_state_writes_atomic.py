"""The five infra state-file writers: same serialized bytes and modes, and a forced
failure before the rename leaves the target's old bytes and no temp file behind."""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from infra import bind_host, config, guidance_index_sync, platform_paths, setup_marker, worktree_reaper_store  # noqa: E402


def _entries(folder: Path) -> list[str]:
    return sorted(child.name for child in folder.iterdir())


@contextlib.contextmanager
def _umask(value: int):
    previous = os.umask(value)
    try:
        yield
    finally:
        os.umask(previous)


def _fail_replace(monkeypatch) -> None:
    def boom(source, target):
        raise OSError(5, "planted os.replace failure")

    monkeypatch.setattr(os, "replace", boom)


# --- bind_host._write_payload ------------------------------------------------


def _payload() -> dict:
    return {"setup": "local", "bind_host": "127.0.0.1"}


def test_bind_host_payload_writes_the_same_bytes_and_mode(tmp_path):
    target = tmp_path / "config.json"
    payload = _payload()
    bind_host._write_payload(target, payload)
    assert target.read_bytes() == (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _entries(tmp_path) == ["config.json"]


def test_bind_host_payload_failure_keeps_old_bytes_and_leaves_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    before = _entries(tmp_path)
    _fail_replace(monkeypatch)
    with pytest.raises(OSError):
        bind_host._write_payload(target, _payload())
    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == before


# --- platform_paths.write_bootstrap -------------------------------------------


def _runtime_paths(tmp_path: Path) -> platform_paths.RuntimePaths:
    workspace = platform_paths.WorkspaceSelection(
        workspace_id="ws-1", root=tmp_path / "ws", name="ws"
    )
    return platform_paths.RuntimePaths(workspace=workspace, state_root=tmp_path / "state")


def _bootstrap_bytes(runtime_paths: platform_paths.RuntimePaths, exposure: dict) -> bytes:
    payload = {
        "version": platform_paths.BOOTSTRAP_VERSION,
        "workspace": {
            "id": runtime_paths.workspace.workspace_id,
            "name": runtime_paths.workspace.name,
            "root": str(runtime_paths.workspace.root),
        },
        "state_root": str(runtime_paths.state_root),
        **exposure,
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def test_write_bootstrap_writes_the_same_bytes_and_mode(tmp_path):
    target = tmp_path / "corsia.json"
    runtime_paths = _runtime_paths(tmp_path)
    exposure = {"setup": "local", "bind_host": "127.0.0.1"}
    platform_paths.write_bootstrap(target, runtime_paths, exposure)
    assert target.read_bytes() == _bootstrap_bytes(runtime_paths, exposure)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_write_bootstrap_failure_keeps_old_bytes_and_leaves_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "corsia.json"
    target.write_text("old", encoding="utf-8")
    before = _entries(tmp_path)
    _fail_replace(monkeypatch)
    with pytest.raises(OSError):
        platform_paths.write_bootstrap(target, _runtime_paths(tmp_path), None)
    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == before


# --- setup_marker._record -------------------------------------------------------


@pytest.fixture
def marker_app(tmp_path, monkeypatch):
    """An app folder whose state root the shell marked, without any database."""
    app_dir = tmp_path / "app"
    state, workspace = app_dir / "state", tmp_path / "work"
    state.mkdir(parents=True)
    workspace.mkdir()
    monkeypatch.setattr(config, "STATE_ROOT", state)
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    original = {
        "state_dir": str(state),
        "workspace": str(tmp_path / "default"),
        "files": {},
    }
    (app_dir / setup_marker.MARKER_FILE).write_text(
        json.dumps(original), encoding="utf-8"
    )
    return app_dir, state, workspace, original


def test_setup_marker_record_writes_the_same_bytes_and_mode(marker_app):
    app_dir, state, workspace, original = marker_app
    target = app_dir / setup_marker.MARKER_FILE
    with _umask(0o022):
        setup_marker.record_created_file("notes.md", "abc123")
    expected = {**original, "files_root": str(workspace), "files": {"notes.md": "abc123"}}
    assert target.read_bytes() == json.dumps(expected, indent=2).encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~0o022
    assert _entries(app_dir) == sorted(["state", setup_marker.MARKER_FILE])


def test_setup_marker_record_failure_keeps_old_bytes_and_leaves_no_temp(marker_app, monkeypatch):
    app_dir, _state, _workspace, _original = marker_app
    target = app_dir / setup_marker.MARKER_FILE
    old = target.read_bytes()
    before = _entries(app_dir)
    _fail_replace(monkeypatch)
    with pytest.raises(OSError):
        setup_marker.record_created_file("notes.md", "abc123")
    assert target.read_bytes() == old
    assert _entries(app_dir) == before


# --- worktree_reaper_store._write ----------------------------------------------


def test_reaper_store_write_writes_the_same_bytes_and_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_ROOT", tmp_path / "state")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    data = {str(worktree): {"head": "abc123", "recorded_at": 1.5}}
    worktree_reaper_store._write(data)
    target = tmp_path / "state" / "worktree_reaper" / "pr_terminal.json"
    assert target.read_bytes() == json.dumps(data, sort_keys=True).encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_reaper_store_write_failure_keeps_old_bytes_and_leaves_no_temp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_ROOT", tmp_path / "state")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    target = tmp_path / "state" / "worktree_reaper" / "pr_terminal.json"
    target.parent.mkdir(parents=True)
    target.write_text("old", encoding="utf-8")
    before = sorted(child.name for child in target.parent.iterdir())
    _fail_replace(monkeypatch)
    with pytest.raises(OSError):
        worktree_reaper_store._write({str(worktree): {"head": "abc123", "recorded_at": 1.5}})
    assert target.read_text(encoding="utf-8") == "old"
    assert sorted(child.name for child in target.parent.iterdir()) == before


# --- guidance_index_sync._write_records ----------------------------------------


def _records() -> list:
    return [{"path": "notes.md", "from": ["100644", "abc123"], "to": None, "commit": "def456"}]


def test_guidance_records_write_the_same_bytes_and_mode(tmp_path):
    target = tmp_path / "unsynced-index.json"
    records = _records()
    guidance_index_sync._write_records(target, records)
    assert target.read_bytes() == json.dumps(records, ensure_ascii=True).encode("utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _entries(tmp_path) == ["unsynced-index.json"]


def test_guidance_records_failure_keeps_old_bytes_and_leaves_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "unsynced-index.json"
    target.write_text("old", encoding="utf-8")
    before = _entries(tmp_path)
    _fail_replace(monkeypatch)
    with pytest.raises(OSError):
        guidance_index_sync._write_records(target, _records())
    assert target.read_text(encoding="utf-8") == "old"
    assert _entries(tmp_path) == before
