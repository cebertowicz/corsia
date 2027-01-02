"""The three subagent harness file writers: today's bytes, modes and cleanup, pinned before and after a move.

Each writer is checked the way a caller meets it: the catalog, the empty config or the
resume transcript that lands in the launch's own folder, what a failed write leaves
behind, and whether the bytes reach the disk before the call returns. Every target is
built under ``tmp_path``; no test touches the real ``~/.codex`` or ``~/.claude``.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from infra import fs_durability
from subagents import cc_transcript_store, codex_env
from subagents.cc_context_types import CCPreparedTranscript, CCTranscriptReconstruction

CATALOG = {"models": [{"id": "gpt-x", "tool_mode": "code_mode_only"}]}
# The writer clears multi_agent_version and neutralizes forced code-mode tool_mode.
CATALOG_BYTES = json.dumps(
    {"models": [{"id": "gpt-x", "tool_mode": None, "multi_agent_version": None}]},
    separators=(",", ":"),
).encode("utf-8")
CATALOG_NAME = "corsia-model-catalog.json"
AUTH = {"auth_mode": "chatgpt", "tokens": {"ACCESS_TOKEN": "tok"}}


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
    monkeypatch.setattr(
        fs_durability, "fsync_directory",
        lambda path: seen.directories.append(Path(path)),
    )
    return seen


@pytest.fixture
def catalog_homes(tmp_path):
    """A source home holding the discovered cache and an isolated destination, both under tmp_path."""
    source = tmp_path / "codex-source"
    source.mkdir()
    (source / "models_cache.json").write_text(json.dumps(CATALOG), encoding="utf-8")
    destination = tmp_path / "codex-isolated"
    destination.mkdir()
    return source, destination


def test_governed_catalog_keeps_today_s_bytes_and_mode(catalog_homes):
    source, destination = catalog_homes
    governed = codex_env._write_governed_model_catalog(source=source, destination=destination)
    assert governed == destination / CATALOG_NAME
    assert governed.read_bytes() == CATALOG_BYTES
    assert stat.S_IMODE(governed.stat().st_mode) == 0o600
    assert _names(destination) == [CATALOG_NAME]


def test_governed_catalog_failure_keeps_the_previous_catalog_and_no_temp(
    catalog_homes, monkeypatch,
):
    source, destination = catalog_homes
    governed = destination / CATALOG_NAME
    governed.write_bytes(b"previous catalog")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        codex_env._write_governed_model_catalog(source=source, destination=destination)
    assert governed.read_bytes() == b"previous catalog"
    assert _names(destination) == [CATALOG_NAME]


def test_governed_catalog_flushes_the_file_and_its_folder(catalog_homes, monkeypatch):
    source, destination = catalog_homes
    flushed = _count_flushes(monkeypatch)
    governed = codex_env._write_governed_model_catalog(source=source, destination=destination)
    assert governed.stat().st_ino in flushed.files
    assert flushed.directories == [destination]


@pytest.fixture
def app_server_homes(tmp_path):
    """A valid subscription source home and an empty isolated destination, both under tmp_path."""
    source = tmp_path / "codex-source"
    source.mkdir()
    (source / "auth.json").write_text(json.dumps(AUTH), encoding="utf-8")
    destination = tmp_path / "codex-isolated"
    return source, destination


def test_controlled_config_keeps_today_s_empty_file_and_mode(app_server_homes):
    source, destination = app_server_homes
    codex_env.clean_codex_app_server_env(source_home=source, isolated_home=destination)
    config = destination / "config.toml"
    assert config.read_bytes() == b""
    assert stat.S_IMODE(config.stat().st_mode) == 0o600


def test_controlled_config_replaces_a_symlink_and_leaves_its_target(app_server_homes, tmp_path):
    source, destination = app_server_homes
    destination.mkdir()
    outside = tmp_path / "outside.toml"
    outside.write_text("poison = true\n", encoding="utf-8")
    config = destination / "config.toml"
    config.symlink_to(outside)
    codex_env.clean_codex_app_server_env(source_home=source, isolated_home=destination)
    assert not config.is_symlink()
    assert config.read_bytes() == b""
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert outside.read_text(encoding="utf-8") == "poison = true\n"


def test_controlled_config_failure_leaves_no_temp_and_no_config(app_server_homes, monkeypatch):
    source, destination = app_server_homes
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        codex_env.clean_codex_app_server_env(source_home=source, isolated_home=destination)
    assert not (destination / "config.toml").exists()
    assert _names(destination) == []


def test_controlled_config_flushes_the_file_and_its_folder(app_server_homes, monkeypatch):
    source, destination = app_server_homes
    flushed = _count_flushes(monkeypatch)
    codex_env.clean_codex_app_server_env(source_home=source, isolated_home=destination)
    config = destination / "config.toml"
    assert config.stat().st_ino in flushed.files
    assert flushed.directories == [destination]


def _prepared_transcript(tmp_path, content: str):
    """A prepared transcript whose target and root live under tmp_path."""
    target = tmp_path / "claude" / "projects" / "-work" / "session-1.jsonl"
    return target, CCPreparedTranscript(
        reconstruction=CCTranscriptReconstruction(
            path=str(target), cc_session_id="session-1", content_hash="hash", line_count=1,
        ),
        content=content,
        transcript_root=str(tmp_path / "claude"),
        project="/work",
        display="hello",
        timestamp="2026-12-19T00:00:00Z",
    )


def test_installed_transcript_keeps_today_s_bytes_and_mode(tmp_path):
    target, prepared = _prepared_transcript(tmp_path, '{"type":"user"}\n')
    returned = cc_transcript_store.install_cc_prepared_transcript(prepared)
    assert returned is prepared.reconstruction
    assert target.read_bytes() == b'{"type":"user"}\n'
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~umask
    assert _names(target.parent) == ["session-1.jsonl"]


def test_installed_transcript_failure_keeps_the_previous_bytes_and_no_temp(tmp_path, monkeypatch):
    target, prepared = _prepared_transcript(tmp_path, '{"type":"user"}\n')
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous transcript")
    _plant_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="planted rename failure"):
        cc_transcript_store.install_cc_prepared_transcript(prepared)
    assert target.read_bytes() == b"previous transcript"
    assert _names(target.parent) == ["session-1.jsonl"]


def test_installed_transcript_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    target, prepared = _prepared_transcript(tmp_path, '{"type":"user"}\n')
    flushed = _count_flushes(monkeypatch)
    cc_transcript_store.install_cc_prepared_transcript(prepared)
    assert target.stat().st_ino in flushed.files
    assert flushed.directories == [target.parent]
