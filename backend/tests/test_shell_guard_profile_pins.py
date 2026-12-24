"""Pins sandbox profile grants and denies for Git operations."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from infra.project_repo_policy import RepoPolicy  # noqa: E402
from tools import shell_guard  # noqa: E402
from tools import repo_sandbox_profile  # noqa: E402
from tools import git_command_shape  # noqa: E402
from tools.base_git_paths import base_git_control_paths  # noqa: E402
from tools.sandbox_git import worktree_folder_rules  # noqa: E402


def _make_repo(tmp_path: Path, name: str = "app") -> Path:
    repo = tmp_path / "workspace" / "projects" / name / "source" / name
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / ".worktrees").mkdir()
    return repo.resolve()


def _register(monkeypatch, policies: list[RepoPolicy]) -> None:
    monkeypatch.setattr(
        repo_sandbox_profile, "list_registered_repo_policies", lambda: policies
    )
    monkeypatch.setattr(
        git_command_shape, "list_registered_repo_policies", lambda: policies
    )
    monkeypatch.setattr(repo_sandbox_profile, "list_unsupported_pinned_repos", lambda _p: [])


def _git_allow(repo: Path) -> str:
    return f'(allow file-read* file-write* (subpath "{repo / ".git"}"))'


def _repo_subpath_allow(repo: Path) -> str:
    return f'(allow file-read* file-write* (subpath "{repo}"))'


def _lock_deny(repo: Path) -> str:
    return f'(deny file-write* (literal "{repo / ".git" / "packed-refs.lock"}"))'


# --- controlled fast-forward policy validation ------------------------------


def test_controlled_policy_with_changed_pin_is_refused_as_changed(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    controlled = RepoPolicy("p", "app", repo, "main", True)
    live = RepoPolicy("p", "app", repo, "dev", True)
    _register(monkeypatch, [live])

    with pytest.raises(
        ValueError,
        match="repository policy changed during controlled fast-forward",
    ):
        shell_guard.pinned_repo_sandbox_profile(
            "", str(repo),
            controlled_policy=controlled,
            controlled_operation="merge",
            policies=[live],
        )


def test_controlled_policy_with_changed_protection_is_refused_as_changed(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    controlled = RepoPolicy("p", "app", repo, "main", True)
    live = RepoPolicy("p", "app", repo, "main", False)
    _register(monkeypatch, [live])

    with pytest.raises(ValueError, match="changed during controlled fast-forward"):
        shell_guard.pinned_repo_sandbox_profile(
            "", str(repo),
            controlled_policy=controlled,
            controlled_operation="fetch",
            policies=[live],
        )


def test_controlled_policy_whose_repo_is_not_live_is_refused_as_changed(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    other = _make_repo(tmp_path, "other")
    controlled = RepoPolicy("p", "app", repo, "main", True)
    live_other = RepoPolicy("p", "other", other, "main", True)
    _register(monkeypatch, [live_other])

    with pytest.raises(ValueError, match="changed during controlled fast-forward"):
        shell_guard.pinned_repo_sandbox_profile(
            "", str(repo),
            controlled_policy=controlled,
            controlled_operation="merge",
            policies=[live_other],
        )


def test_controlled_policy_with_new_enforcement_error_is_refused_as_changed(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    controlled = RepoPolicy("p", "app", repo, "main", True)
    live = RepoPolicy("p", "app", repo, "main", True, "layout changed")
    _register(monkeypatch, [live])

    with pytest.raises(ValueError, match="changed during controlled fast-forward"):
        shell_guard.pinned_repo_sandbox_profile(
            "", str(repo),
            controlled_policy=controlled,
            controlled_operation="merge",
            policies=[live],
        )


# --- controlled operations ---------------------------------------------------


def test_controlled_fetch_grants_git_metadata_but_not_the_whole_repository(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True)
    _register(monkeypatch, [policy])

    profile = shell_guard.pinned_repo_sandbox_profile(
        "", str(repo),
        controlled_policy=policy,
        controlled_operation="fetch",
        policies=[policy],
    )

    allow = _git_allow(repo)
    assert allow in profile
    for path in base_git_control_paths(repo):
        deny = f'(deny file-write* (literal "{path}"))'
        assert profile.index(deny) > profile.rindex(allow)
    assert _repo_subpath_allow(repo) not in profile
    assert f'(deny file-write* (subpath "{repo}"))' in profile


def test_controlled_merge_grants_repository_and_keeps_branch_selector_denies(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True)
    _register(monkeypatch, [policy])

    profile = shell_guard.pinned_repo_sandbox_profile(
        "", str(repo),
        controlled_policy=policy,
        controlled_operation="merge",
        policies=[policy],
    )

    allow = _repo_subpath_allow(repo)
    assert allow in profile
    for name in ("HEAD", "HEAD.lock"):
        deny = f'(deny file-write* (literal "{repo / ".git" / name}"))'
        assert deny in profile
        assert profile.index(deny) > profile.rindex(allow)


def test_unknown_controlled_operation_is_refused(monkeypatch, tmp_path):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True)
    _register(monkeypatch, [policy])

    with pytest.raises(
        ValueError, match="unsupported controlled fast-forward operation"
    ):
        shell_guard.pinned_repo_sandbox_profile(
            "", str(repo),
            controlled_policy=policy,
            controlled_operation="bogus",
            policies=[policy],
        )


def test_controlled_query_grants_no_git_or_repository_write(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True)
    _register(monkeypatch, [policy])

    profile = shell_guard.pinned_repo_sandbox_profile(
        "", str(repo),
        controlled_policy=policy,
        controlled_operation="query",
        policies=[policy],
    )

    assert _git_allow(repo) not in profile
    assert _repo_subpath_allow(repo) not in profile
    assert f'(deny file-write* (subpath "{repo}"))' in profile


# --- registered repositories without a pin or protection ---------------------


def test_registered_repo_without_pin_or_protect_gets_no_git_grant(
    monkeypatch, tmp_path
):
    pinned = _make_repo(tmp_path, "pinned")
    plain = _make_repo(tmp_path, "plain")
    policies = [
        RepoPolicy("p", "pinned", pinned, "main", True),
        RepoPolicy("p", "plain", plain, None, False),
    ]
    _register(monkeypatch, policies)

    plain_profile = shell_guard.pinned_repo_sandbox_profile(
        "git fetch", str(plain)
    )
    pinned_profile = shell_guard.pinned_repo_sandbox_profile(
        "git fetch", str(pinned)
    )

    assert _git_allow(plain) not in plain_profile
    assert str(plain) not in plain_profile
    assert _git_allow(pinned) in pinned_profile
    assert str(plain) not in pinned_profile


def test_profile_is_empty_when_no_registered_repo_is_pinned_or_protected(
    monkeypatch, tmp_path
):
    plain = _make_repo(tmp_path, "plain")
    _register(monkeypatch, [RepoPolicy("p", "plain", plain, None, False)])

    assert shell_guard.pinned_repo_sandbox_profile("git fetch", str(plain)) == ""


def test_profile_rules_are_newline_joined_with_a_trailing_newline(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, [RepoPolicy("p", "app", repo, "main", True)])

    profile = shell_guard.pinned_repo_sandbox_profile("git status", str(repo))

    assert profile.endswith(")\n")
    assert not profile.endswith("\n\n")
    assert profile.startswith(f'(deny file-write* (subpath "{repo}"))\n')


# --- duplicate registrations of one repository -------------------------------


def test_first_policy_for_a_repository_owns_its_folder_rules(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    protected = RepoPolicy("p", "app", repo, "main", True)
    unprotected = RepoPolicy("p", "app", repo, "main", False)
    _register(monkeypatch, [protected, unprotected])
    folder_rules = worktree_folder_rules(repo)

    protected_first = shell_guard.pinned_repo_sandbox_profile(
        "", str(repo), policies=[protected, unprotected]
    )
    unprotected_first = shell_guard.pinned_repo_sandbox_profile(
        "", str(repo), policies=[unprotected, protected]
    )

    base_deny = f'(deny file-write* (subpath "{repo}"))'
    assert base_deny in protected_first
    assert all(rule in protected_first for rule in folder_rules)
    assert base_deny not in unprotected_first
    assert not any(rule in unprotected_first for rule in folder_rules)


# --- raw worktree add on a base ----------------------------------------------


def _worktree_add_profile(monkeypatch, repo: Path, command: str, **kwargs) -> str:
    policy = RepoPolicy("p", "app", repo, "main", True)
    _register(monkeypatch, [policy] + kwargs.get("extra", []))
    return shell_guard.pinned_repo_sandbox_profile(command, str(repo))


def test_worktree_add_drops_only_the_packed_refs_lock_deny(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)

    profile = _worktree_add_profile(
        monkeypatch, repo, "git worktree add --detach .worktrees/r"
    )

    assert _lock_deny(repo) not in profile
    allow = _git_allow(repo)
    controls = base_git_control_paths(repo)
    assert repo / ".git" / "packed-refs.lock" in controls
    for path in controls:
        if path == repo / ".git" / "packed-refs.lock":
            continue
        deny = f'(deny file-write* (literal "{path}"))'
        assert deny in profile
        assert profile.index(deny) > profile.rindex(allow)


def test_worktree_add_receives_git_worktrees_and_repo_literal_allows(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)

    profile = _worktree_add_profile(
        monkeypatch, repo, "git worktree add --detach .worktrees/r"
    )

    assert _git_allow(repo) in profile
    assert (
        f'(allow file-read* file-write* (subpath "{repo / ".worktrees"}"))'
        in profile
    )
    assert f'(allow file-read* file-write* (literal "{repo}"))' in profile


def test_worktree_add_on_unprotected_pinned_base_receives_worktrees_allow(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, [RepoPolicy("p", "app", repo, "main", False)])

    profile = shell_guard.pinned_repo_sandbox_profile(
        "git worktree add --detach .worktrees/r", str(repo)
    )

    assert _git_allow(repo) in profile
    assert (
        f'(allow file-read* file-write* (subpath "{repo / ".worktrees"}"))'
        in profile
    )
    assert f'(allow file-read* file-write* (literal "{repo}"))' in profile
    assert _lock_deny(repo) not in profile


def test_worktree_add_of_existing_local_branch_drops_the_lock_deny(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(
        shell_guard.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    profile = _worktree_add_profile(
        monkeypatch, repo, "git worktree add .worktrees/r feature"
    )

    assert _git_allow(repo) in profile
    assert _lock_deny(repo) not in profile


def test_worktree_add_keeps_the_lock_deny_of_other_registered_repositories(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    other = _make_repo(tmp_path, "other")

    profile = _worktree_add_profile(
        monkeypatch,
        repo,
        "git worktree add --detach .worktrees/r",
        extra=[RepoPolicy("p", "other", other, "main", True)],
    )

    assert _lock_deny(repo) not in profile
    assert _lock_deny(other) in profile


def test_worktree_lock_grants_repo_literal_and_keeps_the_lock_deny(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)

    profile = _worktree_add_profile(
        monkeypatch, repo, "git worktree lock .worktrees/feature"
    )

    assert f'(allow file-read* file-write* (literal "{repo}"))' in profile
    assert _lock_deny(repo) in profile
