"""Tests for scripts/third_party_notices.py."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import third_party_notices as gen  # noqa: E402


def _dist(directory: Path, name: str, version: str, licence: str) -> Path:
    dist = directory / f"{name}-{version}.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nLicense: {licence}\n")
    return dist


def _bundle(tmp_path: Path) -> Path:
    """A tiny made-up app bundle in the current layout."""
    contents = tmp_path / "CORSIA.app" / "Contents"
    resources = contents / "Resources"
    widget = _dist(resources / "python314t" / "backend-packages", "widget", "1.2.3", "MIT")
    (widget / "LICENSE.txt").write_text("The MIT license text of widget.\n")
    _dist(resources / "python" / "omlx-packages", "speaker", "0.8.8", "Apache-2.0")
    _dist(resources / "python" / "classifier-packages", "docify", "0.0.4", "MIT")
    # A tree that is not on the required list: still collected.
    _dist(resources / "python314t" / "lib" / "python3.14t" / "site-packages",
          "pipmove", "26.2.1", "MIT")
    for name, (_, licence_file) in gen.BUNDLED_TOOLS.items():
        tool = resources / "licenses" / name
        tool.mkdir(parents=True)
        (tool / licence_file).write_text(f"The licence text of {name}.\n")
        (tool / "SOURCE").write_text(f"{name} version 2.39.2\n")
    (resources / "licenses" / "ripgrep" / "Cargo.lock").write_text(_locked("flange") + _locked("sprocket"))
    return contents


def _locked(name: str) -> str:
    """One registry crate's entry in a Cargo.lock."""
    return (f'[[package]]\nname = "{name}"\nversion = "0.1.0"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{"0" * 64}"\n')


def _entry(notices: str, heading: str) -> str:
    """One package's entry, from its heading to the next one."""
    return notices.split(f"### {heading}\n", 1)[1].split("\n### ", 1)[0]


def _repo(tmp_path: Path) -> Path:
    """A tiny made-up repo: one npm package and one Rust crate, with a fake registry that also holds ripgrep's crate."""
    repo = tmp_path / "repo"
    gadget = repo / "frontend" / "node_modules" / "gadget"
    gadget.mkdir(parents=True)
    (gadget / "package.json").write_text(json.dumps({"name": "gadget", "version": "4.5.6"}))
    (gadget / "LICENSE").write_text("The license text of gadget.\n")
    lock = {"packages": {"node_modules/gadget": {"version": "4.5.6", "license": "MIT"}}}
    (repo / "frontend" / "package-lock.json").write_text(json.dumps(lock))
    tauri = repo / "desktop" / "src-tauri"
    tauri.mkdir(parents=True)
    (tauri / "Cargo.lock").write_text(_locked("flange"))
    for name in ("flange", "sprocket"):
        crate = tmp_path / "home" / ".cargo" / "registry" / "src" / "index.crates.io-x" / f"{name}-0.1.0"
        crate.mkdir(parents=True)
        (crate / "Cargo.toml").write_text(
            f'[package]\nname = "{name}"\nversion = "0.1.0"\nlicense = "Apache-2.0"\n')
        (crate / "LICENSE").write_text(f"The Apache license text of {name}.\n")
    return repo


def _argv(contents: Path, repo: Path, out: Path) -> list[str]:
    return ["--app-contents", str(contents), "--repo", str(repo), "--out", str(out)]


def _fake_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gen.pathlib.Path, "home", lambda: tmp_path / "home")


def test_generates_notices_from_tiny_bundle(tmp_path, monkeypatch):
    _fake_home(monkeypatch, tmp_path)
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(_bundle(tmp_path), _repo(tmp_path), out)) == 0
    notices = out.read_text()
    for heading in ("### widget 1.2.3 (Python)", "### speaker 0.8.8 (Python)",
                    "### docify 0.0.4 (Python)", "### pipmove 26.2.1 (Python)",
                    "### gadget 4.5.6 (npm)", "### flange 0.1.0 (Rust)",
                    "### git 2.39.2 (bundled tool)"):
        assert heading in notices
    assert "The MIT license text of widget." in notices
    assert "The license text of gadget." in notices
    assert "The Apache license text of flange." in notices
    for name, (licence, _) in gen.BUNDLED_TOOLS.items():
        tool = _entry(notices, f"{name} 2.39.2 (bundled tool)")
        assert f"- Declared licence: {licence}\n" in tool
        assert f"The licence text of {name}." in tool


def test_crates_inside_ripgrep_are_listed_once_with_their_text(tmp_path, monkeypatch):
    _fake_home(monkeypatch, tmp_path)
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(_bundle(tmp_path), _repo(tmp_path), out)) == 0
    notices = out.read_text()
    inside = _entry(notices, "sprocket 0.1.0 (Rust)")
    assert "The Apache license text of sprocket." in inside
    assert "Resources/licenses/ripgrep/Cargo.lock" in inside
    # A crate that both programs use has one entry, which names both locks.
    assert notices.count("### flange 0.1.0 (Rust)") == 1
    assert "desktop/src-tauri/Cargo.lock; Resources/licenses/ripgrep/Cargo.lock" in _entry(notices, "flange 0.1.0 (Rust)")


def test_missing_ripgrep_lock_fails_and_writes_nothing(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    (contents / "Resources" / "licenses" / "ripgrep" / "Cargo.lock").unlink()
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "Resources/licenses/ripgrep/Cargo.lock" in capsys.readouterr().err
    assert not out.exists()


def test_package_in_unrequired_tree_is_still_listed(tmp_path, monkeypatch):
    _fake_home(monkeypatch, tmp_path)
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(_bundle(tmp_path), _repo(tmp_path), out)) == 0
    assert "### pipmove 26.2.1 (Python)" in out.read_text()


def test_second_run_is_byte_identical(tmp_path, monkeypatch):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    first, second = tmp_path / "one.md", tmp_path / "two.md"
    assert gen.main(_argv(contents, repo, first)) == 0
    assert gen.main(_argv(contents, repo, second)) == 0
    assert first.read_bytes() == second.read_bytes()


def test_missing_required_tree_fails_and_writes_nothing(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    shutil.rmtree(contents / "Resources" / "python" / "classifier-packages")
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "Missing bundle input: Resources/python/classifier-packages" in capsys.readouterr().err
    assert not out.exists()


def test_empty_required_tree_fails_and_writes_nothing(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    shutil.rmtree(contents / "Resources" / "python" / "omlx-packages" / "speaker-0.8.8.dist-info")
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    err = capsys.readouterr().err
    assert "Missing bundle input: Resources/python/omlx-packages" in err
    assert "no Python distributions" in err
    assert not out.exists()


def test_missing_bundle_input_fails_loudly(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    shutil.rmtree(contents / "Resources" / "licenses")
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "Resources/licenses" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("tool", sorted(gen.BUNDLED_TOOLS))
@pytest.mark.parametrize("missing", ["folder", "licence text", "SOURCE"])
def test_incomplete_bundled_tool_fails_and_writes_nothing(tmp_path, monkeypatch, capsys, tool, missing):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    folder = contents / "Resources" / "licenses" / tool
    if missing == "folder":
        shutil.rmtree(folder)
    else:
        (folder / ("SOURCE" if missing == "SOURCE" else gen.BUNDLED_TOOLS[tool][1])).unlink()
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert f"Missing bundle input: Resources/licenses/{tool}/" in capsys.readouterr().err
    assert not out.exists()


def test_installed_npm_version_other_than_the_lock_fails(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    (repo / "frontend" / "node_modules" / "gadget" / "package.json").write_text(
        json.dumps({"name": "gadget", "version": "9.9.9"}))
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "frontend/node_modules/gadget is installed at 9.9.9 but locked at 4.5.6" in capsys.readouterr().err
    assert not out.exists()


def test_missing_npm_package_fails_loudly(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    shutil.rmtree(repo / "frontend" / "node_modules" / "gadget")
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "frontend/node_modules/gadget" in capsys.readouterr().err
    assert not out.exists()


def test_missing_crate_source_fails_loudly(tmp_path, monkeypatch, capsys):
    _fake_home(monkeypatch, tmp_path)
    contents, repo = _bundle(tmp_path), _repo(tmp_path)
    shutil.rmtree(tmp_path / "home" / ".cargo" / "registry" / "src" / "index.crates.io-x" / "flange-0.1.0")
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, repo, out)) == 1
    assert "flange-0.1.0" in capsys.readouterr().err
    assert not out.exists()


MIT_TEXT = "Permission is hereby granted, free of charge, to any person obtaining a copy.\n"
BSD3_TEXT = ("Redistributions of source code must retain the above copyright notice.\n"
             "Neither the name of the author may be used to endorse products.\n")


@pytest.mark.parametrize(("declared", "body", "resolved"), [
    ("BSD", BSD3_TEXT, "BSD-3-Clause"),
    ("UNKNOWN", MIT_TEXT, "MIT"),
    # A text that does not fit the declared family changes nothing.
    ("BSD", MIT_TEXT, "BSD-variant-unspecified"),
])
def test_licence_is_resolved_from_text_in_package_folder(tmp_path, monkeypatch, declared, body, resolved):
    _fake_home(monkeypatch, tmp_path)
    contents = _bundle(tmp_path)
    tree = contents / "Resources" / "python314t" / "backend-packages"
    dist = _dist(tree, "gadgetpy", "2.0.0", declared)
    (dist / "top_level.txt").write_text("gadgetpy\n")
    package = tree / "gadgetpy"
    package.mkdir()
    (package / "LICENSE").write_text(body)
    out = tmp_path / "NOTICES.md"
    assert gen.main(_argv(contents, _repo(tmp_path), out)) == 0
    entry = _entry(out.read_text(), "gadgetpy 2.0.0 (Python)")
    assert f"- Declared licence: {resolved}\n" in entry
    assert body in entry