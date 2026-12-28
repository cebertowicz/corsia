"""CORSIA's own Node and uv follow their pins on machines set up before a pin moved."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tarfile
import types

import pytest

from tools import managed_runtime
from tools.own_runtime_refresh import refresh_own_runtimes

_COMMANDS = {"node": ("node", "npm", "npx"), "uv": ("uv", "uvx")}


def _program(path: Path, says: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho {says}\n")
    path.chmod(0o755)


@pytest.fixture(params=["Linux", "Darwin"])
def machine(request, tmp_path, monkeypatch):
    """A computer whose Node and uv came from CORSIA at version 1.0.0; the pins are now 2.0.0."""
    monkeypatch.setattr(managed_runtime.platform, "system", lambda: request.param)
    monkeypatch.setattr(managed_runtime.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    arch, cache, local_bin = managed_runtime.machine_key(), managed_runtime.runtime_cache_root(), tmp_path / "home/.local/bin"
    local_bin.mkdir(parents=True)
    archives = {}
    for kind, commands in _COMMANDS.items():
        for command in commands:
            _program(cache / kind / "1.0.0" / arch / kind / "bin" / command, "old")
            _program(tmp_path / "source" / kind / "bin" / command, "new")
        archives[kind] = tmp_path / f"{kind}.tar.gz"
        with tarfile.open(archives[kind], "w:gz") as archive:
            archive.add(tmp_path / "source" / kind, kind)
        monkeypatch.setitem(managed_runtime.RUNTIME_PINS, kind, {arch: managed_runtime.RuntimePin(
            "2.0.0", archives[kind].as_uri(), hashlib.sha256(archives[kind].read_bytes()).hexdigest(), "tar.gz", f"{kind}/bin/{kind}")})

    def link(*commands: str) -> None:
        for command in commands:
            kind = managed_runtime.COMMAND_RUNTIME[command]
            (local_bin / command).symlink_to(cache / kind / "1.0.0" / arch / kind / "bin" / command)

    return types.SimpleNamespace(
        archives=archives, bin=local_bin, link=link,
        says=lambda command: Path(shutil.which(command, path=str(local_bin))).read_text().split()[-1],
        versions=lambda kind: sorted(path.name for path in (cache / kind).iterdir()),
    )


def test_an_update_moves_every_installer_link_and_a_later_start_drops_the_old_copies(machine):
    machine.link("node", "npm", "npx", "uv", "uvx")

    refresh_own_runtimes()

    assert [machine.says(command) for command in ("node", "npm", "npx", "uv", "uvx")] == ["new"] * 5
    assert not [name for name in os.listdir(machine.bin) if name.startswith(".")]
    # An app connected before the links moved can still be running from the old copy.
    assert machine.versions("node") == machine.versions("uv") == ["1.0.0", "2.0.0"]

    refresh_own_runtimes()

    assert machine.versions("node") == machine.versions("uv") == ["2.0.0"]
    assert machine.says("npx") == "new"


def test_the_persons_own_tools_and_links_are_left_alone(machine, tmp_path):
    _program(machine.bin / "node", "mine")
    _program(tmp_path / "elsewhere" / "uv", "mine")
    (machine.bin / "uv").symlink_to(tmp_path / "elsewhere" / "uv")
    machine.link("npm")

    refresh_own_runtimes()

    assert (machine.says("node"), machine.says("uv"), machine.says("npm")) == ("mine", "mine", "new")
    assert machine.versions("uv") == ["1.0.0"]


def test_with_no_links_nothing_is_fetched_and_the_old_copy_goes_once_the_new_one_is_here(machine):
    refresh_own_runtimes()
    assert machine.versions("node") == ["1.0.0"]

    managed_runtime.ensure_runtime("node", arch=managed_runtime.machine_key())
    refresh_own_runtimes()
    assert machine.versions("node") == ["2.0.0"]


def test_a_failed_download_keeps_the_old_copy_working_and_the_next_start_tries_again(machine, caplog):
    machine.link("node", "uv")
    good = machine.archives["node"].read_bytes()
    machine.archives["node"].write_bytes(b"cut off")

    with caplog.at_level("WARNING", logger="tools.own_runtime_refresh"):
        refresh_own_runtimes()

    assert "could not move CORSIA's node" in caplog.text
    assert (machine.says("node"), machine.says("uv")) == ("old", "new")  # one failure doesn't stop the other

    machine.archives["node"].write_bytes(good)
    refresh_own_runtimes()
    assert machine.says("node") == "new"
