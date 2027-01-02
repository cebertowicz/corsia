"""A tag named like the checked-out branch changes nothing a source checkout reports (#4238).

Git shortens ``refs/heads/main`` to ``heads/main`` when a tag is also named
``main``, and a short ``git fetch origin main`` fetches a remote tag of that name
instead of the branch. These tests run real Git on disposable repositories.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone of ``main`` whose remote has moved one commit ahead."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    remote = (tmp_path / "remote").resolve()
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(remote)],
        check=True, capture_output=True, text=True,
    )
    _git(remote, "commit", "-q", "--allow-empty", "-m", "one")
    local = (tmp_path / "local").resolve()
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(local)],
        check=True, capture_output=True, text=True,
    )
    _git(remote, "commit", "-q", "--allow-empty", "-m", "two")
    return local


def _probe(monkeypatch: pytest.MonkeyPatch, checkout: Path):
    from infra import update_status as mod

    monkeypatch.delenv("CORSIA_TEST_MODE", raising=False)
    monkeypatch.setattr(mod, "_SERVING_ROOT", checkout)
    monkeypatch.setattr(mod.platform_paths, "app_bundle_root", lambda: None)
    mod.invalidate_cache()
    try:
        return mod.update_status(force=True)
    finally:
        mod.invalidate_cache()


@pytest.mark.parametrize("tags", ["none", "local", "remote", "local and remote"])
def test_update_is_found_whatever_tag_shares_the_branch_name(monkeypatch, checkout, tags):
    if tags in ("local", "local and remote"):
        _git(checkout, "tag", "main")
    if tags in ("remote", "local and remote"):
        # The remote's tag points at the old commit: fetching it by mistake
        # would leave origin/main stale and report a false "up to date".
        _git(checkout.parent / "remote", "tag", "main", "HEAD~1")

    status = _probe(monkeypatch, checkout)

    assert status.error is None
    assert status.branch == "main"
    assert status.available is True
    assert status.commits_behind == 1
    assert status.remote_sha == _git(checkout.parent / "remote", "rev-parse", "refs/heads/main")


def test_detached_head_is_still_unknown(monkeypatch, checkout):
    _git(checkout, "checkout", "-q", "--detach")

    status = _probe(monkeypatch, checkout)

    assert status.available is None
    assert "detached" in status.error.lower()


def test_restart_record_names_the_exact_branch(monkeypatch, checkout):
    from infra import restart_authorization as mod

    monkeypatch.setattr(mod, "_SERVING_ROOT", checkout)
    monkeypatch.setenv(mod.RESTART_FLAG_ENV, "1")
    _git(checkout, "tag", "main")

    assert mod.authorize_self_restart().branch == "main"

    _git(checkout, "checkout", "-q", "--detach")
    assert mod.authorize_self_restart().branch == "HEAD"
