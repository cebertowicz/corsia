"""The staged-file list names each file as it is on disk."""

from __future__ import annotations

import subprocess

import pytest

from antipatterns import cli


@pytest.mark.parametrize("name", ["plain.py", "\u674e\u660e.py", "my module.py", 'a"b.py', "tab\there.py"])
def test_a_staged_file_is_listed_whatever_its_name(tmp_path, name):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / name).write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    assert cli._git_staged_files(tmp_path) == [f"backend/{name}"]


def test_nothing_staged_lists_nothing(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    assert cli._git_staged_files(tmp_path) == []
