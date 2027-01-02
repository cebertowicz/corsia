"""Tests for scripts/check_large_files.py."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_large_files import ALLOWLIST, MAX_BYTES, is_allowlisted, main  # noqa: E402


def _write(path: Path, size: int) -> str:
    path.write_bytes(b"x" * size)
    return str(path)


def test_oversized_file_refused(tmp_path, capsys):
    big = _write(tmp_path / "dump.json", MAX_BYTES + 1)
    assert main([big], allowlist={}) == 1
    assert "dump.json" in capsys.readouterr().err


def test_file_at_limit_passes(tmp_path):
    ok = _write(tmp_path / "small.json", MAX_BYTES)
    assert main([ok], allowlist={}) == 0


def test_allowlisted_file_passes(tmp_path):
    big = _write(tmp_path / "icon.png", MAX_BYTES + 1)
    assert main([big], allowlist={f"{tmp_path}/*.png": "shipped asset"}) == 0


def test_entry_covers_its_own_folder_only():
    entry = {"docs/*.png": "screenshots"}
    assert is_allowlisted("docs/activity.png", entry)
    assert not is_allowlisted("docs/guides/activity.png", entry)
    assert not is_allowlisted("other/docs/activity.png", entry)


def test_shipped_subfolders_have_their_own_entries():
    assert is_allowlisted("docs/readme/measurement-dashboard.png", ALLOWLIST)
    assert is_allowlisted("desktop/src-tauri/icons/light/icon.png", ALLOWLIST)


@pytest.mark.parametrize("name", ["big.bin", "\u674e\u660e.bin", "my dump.bin", 'a"b.bin', "tab\there.bin"])
def test_git_modes_flag_a_file_whatever_its_name(tmp_path, monkeypatch, capsys, name):
    def git(*args):
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a")
    git("add", "-A")
    git("commit", "-qm", "base")
    _write(tmp_path / name, MAX_BYTES + 1)
    git("add", "-A")
    git("commit", "-qm", "add big")
    monkeypatch.chdir(tmp_path)
    for mode in (["--base", "HEAD~1"], ["--all"]):
        assert main(mode, allowlist={}) == 1, mode
        assert f"{name}: {MAX_BYTES + 1} bytes" in capsys.readouterr().err
        assert main(mode, allowlist={name: "test"}) == 0, mode
