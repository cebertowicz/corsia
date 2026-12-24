"""Updating a source install fetches the Google Workspace program its release pins."""
from __future__ import annotations

import hashlib
import io
import platform
import sys
import tarfile
from pathlib import Path

import pytest

from service_script_fixtures import run_bash

REPO = Path(__file__).resolve().parents[2]
VERSION = "9.9.9"

# The update step runs the pulled checkout's own code: this stands in for that checkout's pins, with a local download.
PULLED_PINS = """
import dataclasses
from tools import managed_runtime as runtime
for key, pin in list(runtime.RUNTIME_PINS["gws"].items()):
    runtime.RUNTIME_PINS["gws"][key] = dataclasses.replace(pin, version={version!r}, url={url!r}, sha256={sha!r})
"""


@pytest.fixture
def update(tmp_path):
    """Run the update's real fetch step for a checkout that pins gws 9.9.9; return its result and the program's path."""
    archive = tmp_path / "gws.tar.gz"
    body = b"#!/bin/sh\necho gws 9.9.9\n"
    with tarfile.open(archive, "w:gz") as tar:
        member = tarfile.TarInfo("gws")
        member.size, member.mode = len(body), 0o755
        tar.addfile(member, io.BytesIO(body))
    home = tmp_path / "home"
    home.mkdir()

    def run(*, sha: str | None = None, version: str = VERSION):
        python = tmp_path / "python"
        pins = PULLED_PINS.format(
            version=version, url=archive.as_uri(), sha=sha or hashlib.sha256(archive.read_bytes()).hexdigest())
        (tmp_path / "pins.py").write_text(
            "import sys\n" + pins + "code = sys.argv[2]\nexec(compile(code, 'update', 'exec'))\n", encoding="utf-8")
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path}/pins.py" "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        return run_bash(
            """
warn() { printf 'WARN:%s\\n' "$1"; }
fail() { printf 'FAIL:%s\\n' "$1"; }
source scripts/corsia.d/runtime.sh
git() { case "$*" in *symbolic-ref*) echo dev ;; esac; return 0; }
recover_stale_git_index_lock() { return 0; }
redeploy_sync_python_dependencies() { return 0; }
redeploy_build() { echo STEP:build; }
prepare_redeploy_locked "$CHECKOUT" "$CHECKOUT/.git"
""",
            env={"CHECKOUT": str(REPO), "PYTHON": str(python), "HOME": str(home), "XDG_CACHE_HOME": str(home / ".cache")},
        )

    def installed() -> list[Path]:
        return sorted(path for path in home.rglob("gws") if path.is_file())

    return run, installed


def test_an_update_installs_the_gws_its_release_pins(update):
    run, installed = update
    result = run()
    assert result.returncode == 0, result.stderr
    assert "WARN" not in result.stdout and "STEP:build" in result.stdout
    [program] = installed()
    assert VERSION in str(program)
    assert ("linux-" in str(program)) == (platform.system() == "Linux")


def test_an_update_leaves_an_installed_gws_alone(update):
    run, installed = update
    assert run().returncode == 0
    [program] = installed()
    before = program.stat()
    assert run().returncode == 0
    assert installed() == [program] and program.stat().st_ino == before.st_ino


def test_an_update_to_a_new_pin_adds_it_beside_the_version_still_in_use(update):
    run, installed = update
    assert run(version="9.9.8").returncode == 0
    [older] = installed()
    assert run().returncode == 0
    assert older in installed()
    assert [VERSION in str(path) for path in installed()] == [False, True]


def test_a_failed_gws_download_warns_and_the_update_goes_on(update):
    run, installed = update
    result = run(sha="0" * 64)
    assert result.returncode == 0, result.stderr
    assert "WARN:Couldn’t install Google Workspace support." in result.stdout
    assert "STEP:build" in result.stdout and "FAIL" not in result.stdout
    assert installed() == []
