"""The controlled fetch inside the real Safehouse sandbox; listed in ``macos_only_tests.txt``.

``test_git_settings.py`` runs the same command without the sandbox. Here the sandbox decides what git may
read and which settings reach it: the list CORSIA ships lies outside every folder the command is granted, and
one rule opens that file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import certifi
import pytest
from test_git_settings import _authority, _git, clone_from, own_home, shipped  # noqa: F401 - shared fixtures

from connections.github_agent import AgentAccountView
from infra import https_context
from infra.project_repo_policy import RepoPolicy
from tools import controlled_git_sandbox
from tools.shell_environment import safehouse_subprocess_env
from tools.shell_guard import execution_envelope_profile, safehouse_argv

SHIPPED_LIST = Path(certifi.where()).resolve()


@pytest.fixture(autouse=True)
def a_sandbox_can_start(isolated_db) -> None:
    required = os.environ.get("CORSIA_REQUIRE_SAFEHOUSE") == "1"
    if os.environ.get("CORSIA_THREAD_ID"):
        assert not required, "CORSIA_REQUIRE_SAFEHOUSE=1 cannot run inside an agent shell"
        pytest.skip("macOS starts no sandbox inside an agent shell's own")
    if shutil.which("safehouse") is None:
        assert not required, "CORSIA_REQUIRE_SAFEHOUSE=1 but Safehouse is unavailable"
        pytest.skip("Safehouse is not installed")


def _fetch(
    clone: Path, *, without_rule_for: Path | None = None, instead_of_git: str | None = None,
) -> subprocess.CompletedProcess[str]:
    policy = RepoPolicy("p", "app", clone.resolve(), "dev", True)
    env = safehouse_subprocess_env("t")
    profile, argv = controlled_git_sandbox.envelope(
        clone, ["fetch", "--", "origin"], policy=policy, operation="fetch", policies=[policy],
        agent_account=AgentAccountView("not_installed", absent=True), env=env, thread_id="t",
        build_profile=execution_envelope_profile, build_argv=safehouse_argv)
    try:
        if without_rule_for:
            rule = f'\n(allow file-read* (literal "{without_rule_for}"))\n'
            rules = profile.read_text()
            assert rules.count(rule) == 1
            profile.write_text(rules.replace(rule, ""))
        if instead_of_git:
            argv = [*argv[:argv.index("git")], instead_of_git]
        return subprocess.run(argv, cwd=clone, env=env, capture_output=True, text=True, timeout=60, check=False)
    finally:
        profile.unlink()


def test_the_fetch_reaches_a_server_on_the_list_and_no_other(shipped, clone_from, tmp_path):  # noqa: F811
    clone = clone_from(shipped)
    before = _git(clone, "rev-parse", "origin/dev")
    done = _fetch(clone)
    assert done.returncode == 0, done.stderr
    assert _git(clone, "rev-parse", "origin/dev") != before

    refused = _fetch(clone_from(_authority(tmp_path, "other")))
    assert refused.returncode != 0 and "SSL certificate problem" in refused.stderr, refused.stderr


def test_the_settings_arrive_inside_the_sandbox(shipped, clone_from):  # noqa: F811
    clone = clone_from(shipped)
    expected = {name: str(Path(value).resolve()) if name.startswith("GIT_SSL_") else value
                for name, value in https_context.git_settings(clone, "origin").items()}
    seen = _fetch(clone, instead_of_git="/usr/bin/env")
    assert seen.returncode == 0, seen.stderr
    arrived = dict(line.split("=", 1) for line in seen.stdout.splitlines() if "=" in line)
    assert expected.items() <= arrived.items() and "OPENSSL_X509_TEA_DISABLE" in expected


def test_a_list_the_person_gave_git_reaches_the_sandboxed_fetch(shipped, clone_from, tmp_path, monkeypatch):  # noqa: F811
    own = _authority(tmp_path, "own")
    monkeypatch.setenv("GIT_SSL_CAINFO", str(own.ca_file))
    done = _fetch(clone_from(own))
    assert done.returncode == 0, done.stderr
    assert _fetch(clone_from(shipped)).returncode != 0


def test_one_rule_opens_the_list_corsia_ships(shipped, clone_from, monkeypatch):  # noqa: F811
    """The shipped list doesn't hold the test server's authority, so reading it ends in a refused certificate."""
    monkeypatch.setattr(certifi, "where", lambda: str(SHIPPED_LIST))
    clone = clone_from(shipped)
    read = _fetch(clone)
    assert read.returncode != 0 and "SSL certificate problem" in read.stderr, read.stderr

    unread = _fetch(clone, without_rule_for=SHIPPED_LIST)
    assert unread.returncode != 0 and "error setting certificate" in unread.stderr, unread.stderr
