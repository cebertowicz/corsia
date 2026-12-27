"""The git commands CORSIA runs against a remote trust the list it ships on a Mac, unless the person chose one.

The remote is a real repository on a real HTTPS socket on 127.0.0.1, and git runs unreplaced. A throwaway
list stands in for the shipped one.
"""

from __future__ import annotations

import functools
import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path

import certifi
import pytest
from mailhost_fakes import Authority, make_authority
from service_script_fixtures import run_bash
from shell_platform_helpers import use_mac_shell

from core import repo_staleness_notice
from infra import https_context, update_status
from tools import controlled_git_sandbox, worktrees

BACKEND = Path(__file__).resolve().parents[1]
NAMES = ("GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE", "CURL_SSL_BACKEND",
         "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class _Files(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass


def _authority(tmp_path: Path, name: str) -> Authority:
    (tmp_path / name).mkdir()
    return make_authority(tmp_path / name, name)


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch) -> None:
    """No setting of this machine's reaches git."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def shipped(tmp_path, monkeypatch) -> Authority:
    """On a Mac, with a shipped list that holds this one authority. The system's list doesn't."""
    authority = _authority(tmp_path, "shipped")
    (tmp_path / "added").mkdir()
    monkeypatch.setattr(https_context, "_ON_A_MAC", True)
    monkeypatch.setattr(https_context, "_ADDED_ON_A_MAC", str(tmp_path / "added"))
    monkeypatch.setattr(certifi, "where", lambda: str(authority.ca_file))
    return authority


@pytest.fixture
def clone_from(tmp_path):
    """Serve a repository under one authority's certificate; returns a clone that is one commit behind it."""
    running = []

    def start(authority: Authority) -> Path:
        name = authority.ca_file.parent.name
        author, served, clone = (tmp_path / f"{name}-{part}" for part in ("author", "served", "clone"))
        _git(tmp_path, "-c", "init.defaultRefFormat=files", "init", "-q", "-b", "dev", str(author))
        commit = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-q", "--allow-empty", "-m")
        _git(author, *commit, "first")
        _git(tmp_path, "clone", "-q", str(author), str(clone))
        _git(author, *commit, "second")
        _git(tmp_path, "clone", "-q", "--bare", str(author), str(served))
        _git(served, "update-server-info")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Files, directory=str(served)))
        server.socket = authority.server_context().wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        _git(clone, "remote", "set-url", "origin", f"https://127.0.0.1:{server.server_address[1]}")
        return clone

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def _reached(returncode: int, errors: str) -> bool:
    """Whether git got through; when it didn't, the certificate was the reason."""
    assert returncode == 0 or any(words in errors for words in ("certificate", "peer not verified")), errors
    return returncode == 0


def _update_check(clone: Path, _tmp_path, monkeypatch) -> bool:
    monkeypatch.setattr(update_status, "_SERVING_ROOT", clone)
    try:
        update_status._git(["fetch", "--quiet", "origin", "refs/heads/dev"])
    except RuntimeError as error:
        return _reached(1, str(error))
    return True


def _behind_notice(clone: Path, _tmp_path, _monkeypatch) -> bool:
    result = repo_staleness_notice._run_git(clone, ["ls-remote", "--heads", "origin", "refs/heads/dev"], 20)
    return _reached(result.returncode, result.stderr)


def _new_worktree(clone: Path, _tmp_path, _monkeypatch) -> bool:
    result = worktrees._git(clone, ["fetch", "origin"], operation="fetch", check=False)
    return _reached(result.returncode, result.stderr)


def _fast_forward(clone: Path, _tmp_path, monkeypatch) -> bool:
    """The command the sandbox is given, run without the sandbox; the rules it needs are checked."""
    use_mac_shell(monkeypatch)
    profile, argv = controlled_git_sandbox.envelope(
        clone, ["fetch", "--", "origin"], policy=None, operation="fetch", policies=[], agent_account=None,
        env=dict(os.environ), thread_id="t", build_profile=lambda *_args, **_kwargs: "(version 1)",
        build_argv=lambda *_args, **_kwargs: ["safehouse", "--", "/bin/bash"])
    rules = profile.read_text()
    profile.unlink()
    given = dict(setting.split("=", 1) for setting in argv if setting.startswith("GIT_SSL_"))
    assert rules == "(version 1)" + "".join(
        f'\n(allow file-read* ({kind} "{given[name]}"))\n'
        for name, kind in (("GIT_SSL_CAINFO", "literal"), ("GIT_SSL_CAPATH", "subpath")) if name in given)
    # Safehouse passes on neither name, so only the command itself can carry them.
    passed_on = {name: value for name, value in os.environ.items() if not name.startswith("GIT_SSL_")}
    result = subprocess.run(
        argv[argv.index("--") + 1:], cwd=clone, env=passed_on, capture_output=True, text=True, check=False)
    return _reached(result.returncode, result.stderr)


def _source_update(clone: Path, tmp_path, _monkeypatch) -> bool:
    """The real script and the real helper. The stand-in Python only names the throwaway list first."""
    prelude = tmp_path / "prelude.py"
    prelude.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(BACKEND)!r})\n"
        "import certifi\nfrom infra import https_context\n"
        f"https_context._ON_A_MAC = True\nhttps_context._ADDED_ON_A_MAC = {https_context._ADDED_ON_A_MAC!r}\n"
        f"certifi.where = lambda: {certifi.where()!r}\n"
        "code = sys.argv.pop(1)\nexec(code)\n")
    python = tmp_path / "python"
    python.write_text(f'#!/bin/sh\nshift 3\nexec "{sys.executable}" -B "{prelude}" "$@"\n')  # drops -I -B -c
    python.chmod(0o755)
    result = run_bash(
        """
uname() { echo Darwin; }
fail() { printf '%s\\n' "$*" >&2; }
source scripts/corsia.d/runtime.sh
redeploy_sync_python_dependencies() { return 0; }
redeploy_build() { return 0; }
prepare_redeploy_locked "$CHECKOUT" "$CHECKOUT/.git"
""", env={"CHECKOUT": str(clone), "PYTHON": str(python)})
    assert result.returncode in (0, 41), result.stderr
    return _reached(result.returncode, result.stderr)


every_command = pytest.mark.parametrize(
    "reaches", [_update_check, _behind_notice, _new_worktree, _fast_forward, _source_update])


@every_command
def test_with_nothing_set_only_the_shipped_list_counts(reaches, shipped, clone_from, tmp_path, monkeypatch):
    assert reaches(clone_from(shipped), tmp_path, monkeypatch)
    assert not reaches(clone_from(_authority(tmp_path, "other")), tmp_path, monkeypatch)


@every_command
def test_a_list_the_person_gave_git_wins(reaches, shipped, clone_from, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    _git(tmp_path, "config", "--global", "http.sslCAInfo", str(own.ca_file))
    assert reaches(clone_from(own), tmp_path, monkeypatch)
    assert not reaches(clone_from(shipped), tmp_path, monkeypatch)


@every_command
def test_a_list_the_person_gave_git_in_the_environment_wins(reaches, shipped, clone_from, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    monkeypatch.setenv("GIT_SSL_CAINFO", str(own.ca_file))
    assert reaches(clone_from(own), tmp_path, monkeypatch)
    assert not reaches(clone_from(shipped), tmp_path, monkeypatch)


def _address(clone: Path) -> str:
    return _git(clone, "remote", "get-url", "origin")


CHOICES = {
    "list for every address": lambda clone, own, _env: _git(clone, "config", "--global", "http.sslCAInfo", own),
    "folder for every address": lambda clone, own, _env: _git(
        clone, "config", "--global", "http.sslCAPath", str(Path(own).parent)),
    "list for this address": lambda clone, own, _env: _git(
        clone, "config", "--global", f"http.{_address(clone)}/.sslCAInfo", own),
    "folder for this address": lambda clone, own, _env: _git(
        clone, "config", "--global", f"http.{_address(clone)}/.sslCAPath", str(Path(own).parent)),
    "list in this repository": lambda clone, own, _env: _git(clone, "config", "http.sslCAInfo", own),
    "list for every program": lambda _clone, own, env: env("SSL_CERT_FILE", own),
    "keychain for every address": lambda clone, _own, _env: _git(
        clone, "config", "--global", "http.sslBackend", "secure-transport"),
    "keychain for this address": lambda clone, _own, _env: _git(
        clone, "config", "--global", f"http.{_address(clone)}/.sslBackend", "secure-transport"),
    "keychain in the environment": lambda _clone, _own, env: env("CURL_SSL_BACKEND", "secure-transport"),
}


@pytest.mark.parametrize("choose", CHOICES.values(), ids=CHOICES)
def test_each_way_of_choosing_a_list_leaves_git_alone(choose, shipped, clone_from, tmp_path, monkeypatch):
    clone = clone_from(shipped)
    assert https_context.git_settings(clone, "origin")
    choose(clone, str(_authority(tmp_path, "own").ca_file), monkeypatch.setenv)
    assert https_context.git_settings(clone, "origin") == {}


def test_a_repository_cannot_choose_the_keychain(shipped, clone_from):
    clone = clone_from(shipped)
    given = https_context.git_settings(clone, "origin")
    _git(clone, "config", "http.sslBackend", "secure-transport")
    assert given and https_context.git_settings(clone, "origin") == given
    _git(clone, "config", "--unset", "http.sslBackend")
    _git(clone, "config", "http.userAgent", "x\nglobal\thttp.sslbackend secure-transport")
    assert https_context.git_settings(clone, "origin") == given


def test_a_setting_that_is_not_utf_8_changes_nothing(shipped, clone_from, tmp_path, monkeypatch):
    clone = clone_from(shipped)
    (tmp_path / "home" / ".gitconfig").write_bytes(b"[http]\n\tuserAgent = caf\xe9\n")
    assert _update_check(clone, tmp_path, monkeypatch)
    _git(clone, "config", "--global", "http.sslBackend", "secure-transport")
    assert https_context.git_settings(clone, "origin") == {}


@pytest.mark.parametrize("name", ["GIT_SSL_CAINFO", "GIT_SSL_CAPATH"])
def test_what_the_person_gave_git_in_the_environment_is_all_it_gets(name, shipped, clone_from, monkeypatch):
    monkeypatch.setenv(name, "/own")
    assert https_context.git_settings(clone_from(shipped), "origin") == {name: "/own"}


def test_a_choice_for_another_address_does_not_count(shipped, clone_from, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    _git(tmp_path, "config", "--global", "http.https://elsewhere.example/.sslCAInfo", str(own.ca_file))
    assert _update_check(clone_from(shipped), tmp_path, monkeypatch)


def test_an_authority_added_to_macos_certificate_folder_counts_too(shipped, clone_from, tmp_path, monkeypatch):
    own = _authority(tmp_path, "own")
    name = subprocess.run(["openssl", "x509", "-noout", "-subject_hash", "-in", str(own.ca_file)],
                          capture_output=True, text=True, check=True).stdout.strip()
    (tmp_path / "added" / f"{name}.0").write_bytes(own.ca_file.read_bytes())
    assert _update_check(clone_from(own), tmp_path, monkeypatch)


@pytest.mark.parametrize("address", ["git@example.invalid:a/b.git", "ssh://git@example.invalid/a/b", "/srv/a.git"])
def test_a_remote_that_is_not_https_is_left_alone(address, shipped, clone_from):
    clone = clone_from(shipped)
    _git(clone, "remote", "set-url", "origin", address)
    assert https_context.git_settings(clone, "origin") == {}


def test_an_address_the_person_rewrites_to_ssh_is_left_alone(shipped, clone_from):
    clone = clone_from(shipped)
    _git(clone, "config", "--global", "url.git@example.invalid:.insteadOf", _address(clone))
    assert https_context.git_settings(clone, "origin") == {}


def test_a_plain_pull_is_checked_against_the_remote_it_uses(shipped, clone_from):
    clone = clone_from(shipped)
    _git(clone, "remote", "add", "work", "git@example.invalid:a/b.git")
    assert https_context.git_settings(clone)
    _git(clone, "config", "branch.dev.remote", "work")
    assert https_context.git_settings(clone) == {}


def test_off_a_mac_git_is_left_alone(shipped, clone_from, monkeypatch):
    clone = clone_from(shipped)
    monkeypatch.setattr(https_context, "_ON_A_MAC", False)
    assert https_context.git_settings(clone, "origin") == {}
