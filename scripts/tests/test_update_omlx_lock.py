"""Tests for scripts/update_omlx_lock.py."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import update_omlx_lock as lock  # noqa: E402


def _item(name: str, version: str, *, direct: bool = False) -> dict:
    return {"is_direct": direct, "metadata": {"name": name, "version": version}}


def test_lock_pins_index_packages_and_the_release_but_not_git_commits():
    report = {"install": [
        _item("omlx", "0.8.8", direct=True),
        _item("mlx-lm", "0.32.3.dev8+g0d4d3d04f", direct=True),
        _item("typing_extensions", "4.16.0"),
        _item("Jinja2", "3.1.6"),
    ]}
    lines = lock.lock_text("0.8.8", report).splitlines()
    assert [line for line in lines if not line.startswith("#")] == [
        "jinja2==3.1.6", "omlx==0.8.8", "typing-extensions==4.16.0",
    ]


def test_the_committed_lock_has_the_header_the_script_writes():
    assert lock.LOCK.read_text().startswith(lock.HEADER)
