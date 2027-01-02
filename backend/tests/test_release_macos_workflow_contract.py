"""A dev build of the macOS app may reuse source packages an earlier dev build compiled.

docs/security/supply-chain.md promises that a stable release never does. The saved copies carry
no checksum, so these tests hold the condition, the key and the build script's choice in place.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github/workflows"
BUILD_SCRIPT = REPO_ROOT / "desktop/scripts/build-macos-bundle.sh"
SOURCE_PACKAGES = "duckdb,fastuuid,pycrdt,zstandard"
NAME = "Name this dev build's saved source packages"
RESTORE = "Restore the saved source packages"
BUILD = "Stamp and build unsigned app"
SAVE = "Save the source packages this build compiled"
DIR_OUTPUT = "${{ steps.source-packages.outputs.dir }}"
KEY_OUTPUT = "${{ steps.source-packages.outputs.key }}"


def _build_job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load((WORKFLOWS / "release-macos.yml").read_text())["jobs"]["build"]
    return job


def _build_steps() -> dict[str, dict[str, Any]]:
    return {step["name"]: step for step in _build_job()["steps"] if "name" in step}


def test_only_a_dev_build_on_the_dev_branch_names_a_saved_copy() -> None:
    steps = _build_steps()
    assert _build_job()["env"]["CHANNEL"] == "${{ github.event_name == 'schedule' && 'dev' || inputs.channel }}"
    assert steps[NAME]["id"] == "source-packages"
    assert steps[NAME]["if"] == "env.CHANNEL == 'dev' && github.ref == 'refs/heads/dev'"
    # Skipped, the naming step leaves both outputs empty: nothing is restored or saved, and the
    # build script gets an empty folder name, which it treats as unset.
    assert steps[RESTORE]["if"] == "steps.source-packages.outputs.key != ''"
    assert steps[SAVE]["if"] == (
        "steps.source-packages.outputs.key != '' && steps.restore-source-packages.outputs.cache-hit != 'true'"
    )
    assert steps[BUILD]["env"] == {"CORSIA_DEV_WHEELHOUSE": DIR_OUTPUT}
    # No other workflow line can hand the build script a folder.
    named = [
        (path.name, line.strip())
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for line in path.read_text().splitlines()
        if "CORSIA_DEV_WHEELHOUSE" in line
    ]
    assert named == [("release-macos.yml", f"CORSIA_DEV_WHEELHOUSE: {DIR_OUTPUT}")]


def test_the_saved_copy_is_restored_by_exact_key_and_saved_only_after_the_build() -> None:
    steps = _build_steps()
    # No restore-keys: a near match would be a copy built from other pins.
    assert steps[RESTORE]["with"] == {"path": DIR_OUTPUT, "key": KEY_OUTPUT}
    assert steps[SAVE]["with"] == {"path": DIR_OUTPUT, "key": KEY_OUTPUT}
    assert steps[RESTORE]["id"] == "restore-source-packages"
    for name in (RESTORE, SAVE):
        assert steps[name]["continue-on-error"] is True, name
    order = list(steps)
    assert order.index(NAME) < order.index(RESTORE) < order.index(BUILD) < order.index(SAVE)
    # Everything that decides what the compiled files contain. Drop one and a change to it would
    # reuse copies built the old way.
    assert steps[NAME]["env"]["PINS"] == (
        "${{ hashFiles('backend/requirements.lock', 'backend/requirements_314t.py', "
        "'desktop/scripts/build-macos-bundle.sh', 'desktop/scripts/install-rust-toolchain.sh') }}"
    )


def test_the_app_never_shares_a_saved_copy_with_the_test_jobs() -> None:
    # unit-tests.yml and unit-tests-macos.yml keep wheels of the same four packages, compiled with
    # their own Python for the tests, under a key that ignores the compiler. Those must not end up inside the app.
    others = [path.name for path in WORKFLOWS.glob("*.yml") if "dev-source-packages" in path.read_text()]
    assert others == ["release-macos.yml"]
    assert "source-wheels" not in (WORKFLOWS / "release-macos.yml").read_text()


def _name_copy(tmp_path: Path, xcrun: str, pins: str = "pins") -> dict[str, str]:
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "xcrun").write_text(f"#!/bin/sh\n{xcrun}\n")
    (tools / "xcrun").chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    env = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "PINS": pins,
        "GITHUB_OUTPUT": str(output),
        "RUNNER_TEMP": "/runner",
    }
    subprocess.run(["bash", "-c", _build_steps()[NAME]["run"]], env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def test_a_new_compiler_or_new_pins_name_a_new_copy(tmp_path: Path) -> None:
    first = _name_copy(tmp_path, "echo clang 17")
    assert re.fullmatch(r"dev-source-packages-[0-9a-f]{12}-pins", first["key"])
    assert first["dir"] == "/runner/dev-source-packages"
    assert _name_copy(tmp_path, "echo clang 17") == first
    assert _name_copy(tmp_path, "echo clang 18")["key"] != first["key"]
    assert _name_copy(tmp_path, "echo clang 17", pins="other")["key"] != first["key"]


def test_an_unreadable_compiler_names_no_copy(tmp_path: Path) -> None:
    assert _name_copy(tmp_path, "exit 1") == {}


def test_every_pip_in_the_build_uses_pythons_own_certificate_check() -> None:
    script = BUILD_SCRIPT.read_text()
    setting = "\nexport PIP_USE_DEPRECATED=legacy-certs\n"
    assert script.count("PIP_USE_DEPRECATED") == script.count(setting) == 1
    before, after = script.split(setting)
    assert "-m pip" not in before and "-m pip" in after


def _install_source_packages(tmp_path: Path, wheelhouse: str | None, copies_install: bool) -> tuple[list[str], str]:
    """Run the build script's own lines with a stand-in Python that records each pip call."""
    script = BUILD_SCRIPT.read_text()
    start = script.index("source_packages=(--no-binary")
    last = '--requirement "$BUILD_ROOT/backend-requirements.txt"\n'
    lines = script[start : script.index(last, start) + len(last)]
    python = tmp_path / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"pip "*) echo "$*" >> "$CALLS" ;;\n'
        "esac\n"
        'case "$*" in\n'
        '  *source-packages-check*) exit "$CHECK_EXIT" ;;\n'
        '  *"pip wheel"*) touch "$CORSIA_DEV_WHEELHOUSE/new.whl" ;;\n'
        "esac\n"
    )
    python.chmod(0o755)
    calls = tmp_path / "calls"
    calls.write_text("")
    env = {key: value for key, value in os.environ.items() if key != "CORSIA_DEV_WHEELHOUSE"}
    env |= {
        "PYTHON": str(python),
        "ROOT": str(REPO_ROOT),
        "BUILD_ROOT": str(tmp_path),
        "BUNDLE_ROOT": str(tmp_path / "bundle"),
        "CALLS": str(calls),
        "CHECK_EXIT": "0" if copies_install else "1",
    }
    if wheelhouse is not None:
        env["CORSIA_DEV_WHEELHOUSE"] = wheelhouse
    done = subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{lines}"], env=env, check=True, capture_output=True, text=True
    )
    return calls.read_text().splitlines(), done.stdout


@pytest.mark.parametrize("wheelhouse", [None, ""])
def test_without_a_saved_copy_the_app_install_compiles_the_four_packages(
    tmp_path: Path, wheelhouse: str | None
) -> None:
    calls, output = _install_source_packages(tmp_path, wheelhouse, copies_install=True)
    # An empty name is what a stable release passes.
    assert len(calls) == 1
    assert f"--no-binary {SOURCE_PACKAGES}" in calls[0]
    assert "--find-links" not in calls[0]
    assert "source packages:" not in output


def test_saved_copies_that_install_are_reused(tmp_path: Path) -> None:
    folder = tmp_path / "wheels"
    folder.mkdir()
    (folder / "old.whl").touch()
    calls, output = _install_source_packages(tmp_path, str(folder), copies_install=True)
    check, install = calls
    # The check may use nothing but the folder, or a missing copy would pass unseen.
    assert "--no-index" in check and f"--find-links {folder}" in check
    assert f"--find-links {folder}" in install and "--no-binary" not in install
    assert [wheel.name for wheel in folder.iterdir()] == ["old.whl"]
    assert "source packages: reused saved copies in " in output


@pytest.mark.parametrize("folder_exists", [True, False])
def test_saved_copies_that_do_not_install_are_all_replaced(tmp_path: Path, folder_exists: bool) -> None:
    folder = tmp_path / "wheels"
    if folder_exists:
        folder.mkdir()
        (folder / "old.whl").touch()
    calls, output = _install_source_packages(tmp_path, str(folder), copies_install=False)
    _check, compile_all, install = calls
    assert "pip wheel" in compile_all and f"--no-binary {SOURCE_PACKAGES}" in compile_all
    assert f"--find-links {folder}" in install
    assert [wheel.name for wheel in folder.iterdir()] == ["new.whl"]
    assert "source packages: compiled in " in output
