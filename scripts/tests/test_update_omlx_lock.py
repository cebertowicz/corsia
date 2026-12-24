"""Tests for scripts/update_omlx_lock.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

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


def _dist(folder: Path, name: str, version: str, *, direct: bool = False) -> None:
    info = folder / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    if direct:
        (info / "direct_url.json").write_text("{}")


def test_check_names_an_installed_package_the_list_does_not_pin(monkeypatch, tmp_path):
    listed = tmp_path / "omlx_requirements.lock"
    listed.write_text("# header\nomlx==0.8.8\ntyping-extensions==4.16.0\n")
    monkeypatch.setattr(lock, "LOCK", listed)
    folder = tmp_path / "omlx-packages"
    monkeypatch.setattr(sys, "argv", ["update_omlx_lock.py", "--check", str(folder)])
    with pytest.raises(SystemExit, match="No packages found"):
        lock.main()
    _dist(folder, "omlx", "0.8.8", direct=True)
    _dist(folder, "mlx_lm", "0.32.3", direct=True)
    _dist(folder, "typing_extensions", "4.16.0")
    lock.main()
    _dist(folder, "New.Dependency", "1.0")
    with pytest.raises(SystemExit, match="Not pinned in omlx_requirements.lock: new-dependency==1.0"):
        lock.main()


def test_the_committed_lock_has_the_header_the_script_writes():
    assert lock.LOCK.read_text().startswith(lock.HEADER)
