"""A registered repository's ``.git`` and the folders above it keep their names.

The integration cases run through real Safehouse in L3; a local skip proves nothing.
"""
from __future__ import annotations

from dataclasses import replace
import shlex
import subprocess

import pytest

from infra.project_repo_policy import RepoPolicy, UnsupportedPinnedRepo
from tools import git_command_shape
from tools import repo_sandbox_profile
from tools import shell_guard
from tools.host_path_policy import ProtectedHostPathPolicy
from tests.test_worktree_folder_sandbox import (  # noqa: F401
    protect_base, repository_sandbox, unchanged,
)

RENAME = "/usr/bin/perl -e 'rename($ARGV[0], $ARGV[1]) or die $!'"
# renameatx_np(AT_FDCWD, from, AT_FDCWD, to, RENAME_SWAP): trades two names in one step.
SWAP = "/usr/bin/perl -e 'syscall(488, -2, $ARGV[0], -2, $ARGV[1], 2) == 0 or die $!'"


@pytest.fixture
def repo_name():
    """One folder between the writable root and the repository."""
    return "above/repo"


def held(path):
    folders = " ".join(f'(literal "{folder}")' for folder in (path, *path.parents))
    return f"(deny file-write-create file-write-unlink {folders})"


@pytest.fixture
def registered(tmp_path, monkeypatch):
    repo = tmp_path.resolve() / "above" / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(repo_sandbox_profile, "_has_verified_worktree", lambda *_: True)
    monkeypatch.setattr(repo_sandbox_profile, "_verified_worktrees", lambda *_: [repo / ".worktrees" / "own"])
    monkeypatch.setattr(repo_sandbox_profile, "list_unsupported_pinned_repos", lambda _: [])

    def make(**changes):
        policy = RepoPolicy(**{
            "project_id": "project", "repo_name": "repo", "path": repo,
            "pinned_branch": "main", "protect_base_checkout": True, **changes,
        })
        monkeypatch.setattr(git_command_shape, "list_registered_repo_policies", lambda: [policy])
        return policy
    return make


@pytest.mark.parametrize("changes", [
    {}, {"protect_base_checkout": False}, {"pinned_branch": None},
    {"pinned_branch": None, "protect_base_checkout": False, "enforcement_error": "broken"},
    {"pinned_branch": None, "protect_base_checkout": False, "source_binding_valid": False},
], ids=["protected", "pinned-only", "protected-unpinned", "error", "unbound"])
def test_every_ruled_repository_is_held_in_place(registered, changes):
    policy = registered(**changes)
    text = shell_guard.pinned_repo_sandbox_profile(
        "printf probe", str(policy.path), policies=[policy], grant_policies=[policy],
    )
    assert text.splitlines().count(held(policy.path / ".git")) == 1


@pytest.mark.parametrize("missing,file_instead", [
    (["repo"], False), (["above", "repo"], False), (["above", "repo"], True),
], ids=["repository", "parent-too", "file-instead-of-parent"])
def test_only_folders_above_are_held(registered, missing, file_instead):
    policy = registered(source_binding_valid=False, enforcement_error="source binding 'repo' is missing")
    (policy.path / ".git").rmdir()
    policy.path.rmdir()
    if "above" in missing:
        policy.path.parent.rmdir()
    if file_instead:
        policy.path.parent.write_text("an ordinary file")
    text = shell_guard.pinned_repo_sandbox_profile("printf probe", str(policy.path), policies=[policy])
    kept = [folder for folder in (policy.path / ".git").parents if folder.name not in missing]
    folders = " ".join(f'(literal "{folder}")' for folder in (policy.path / ".git", *kept))
    assert f"(deny file-write-create file-write-unlink {folders})" in text.splitlines()
    assert f'(deny file-write* (subpath "{policy.path}"))' in text.splitlines()


def test_a_folder_that_cannot_be_looked_at_is_held(registered, monkeypatch):
    policy = registered()
    above = policy.path.parent
    stat = type(above).stat

    def refuse(path, **options):
        if path == above:
            raise PermissionError(13, "Permission denied")
        return stat(path, **options)
    monkeypatch.setattr(type(above), "stat", refuse)
    assert held(policy.path / ".git") in shell_guard.pinned_repo_sandbox_profile(
        "printf probe", str(policy.path), policies=[policy],
    ).splitlines()


@pytest.mark.parametrize("command,controlled,granted", [
    ("printf probe", None, '(subpath "{repo}/.git")'),
    ("git fetch origin", None, '(subpath "{repo}/.git")'),
    ("git worktree add .worktrees/next next", None, '(literal "{repo}")'),
    ("git worktree remove .worktrees/own", None, '(literal "{repo}")'),
    ("", "fetch", '(subpath "{repo}/.git")'), ("", "merge", '(subpath "{repo}")'),
])
def test_no_grant_of_the_repository_follows_the_rule(registered, monkeypatch, command, controlled, granted):
    policy = registered()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for args in (
        ["init", "-b", "main"], ["remote", "add", "origin", "elsewhere"],
        ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-m", "one"],
        ["branch", "next"],
    ):
        subprocess.run(["git", *args], cwd=policy.path, check=True, capture_output=True)
    text = shell_guard.pinned_repo_sandbox_profile(
        command, str(policy.path), policies=[policy], grant_policies=[policy],
        controlled_policy=policy if controlled else None, controlled_operation=controlled,
    )
    before, rule, after = text.partition(held(policy.path / ".git"))
    assert rule
    assert f"(allow file-read* file-write* {granted.format(repo=policy.path)})" in before.splitlines()
    assert "(allow file-read* file-write* " not in after


def test_git_data_kept_elsewhere_is_held_in_place_too(registered, tmp_path, monkeypatch):
    policy = registered()
    elsewhere = tmp_path.resolve() / "stores" / "repo.git"
    elsewhere.mkdir(parents=True)
    monkeypatch.setattr(repo_sandbox_profile, "list_unsupported_pinned_repos", lambda _: [
        UnsupportedPinnedRepo(policy=policy, reason="external", metadata_roots=(elsewhere,)),
    ])
    text = shell_guard.pinned_repo_sandbox_profile("printf probe", str(policy.path), policies=[policy])
    assert held(elsewhere) in text.splitlines()


@pytest.mark.parametrize("folders", [
    [], ["known_hosts"], ["known_hosts.old"], ["known_hosts", "known_hosts.old"],
], ids=["files", "current", "old", "both"])
def test_the_ssh_host_list_is_granted_only_as_a_file(registered, tmp_path, monkeypatch, folders):
    home = tmp_path.resolve() / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    names = ["known_hosts", "known_hosts.old"]
    policies = []
    for name in folders:
        (ssh / name / "repo" / ".git").mkdir(parents=True)
        policies.append(registered(path=ssh / name / "repo", repo_name=name))
    if "known_hosts" not in folders:
        (ssh / "known_hosts").write_text("host key\n")  # known_hosts.old stays missing: it may be made
    monkeypatch.setattr(
        shell_guard, "current_protected_host_path_policy",
        lambda **_: ProtectedHostPathPolicy(home, tmp_path / "state"),
    )
    monkeypatch.setattr(shell_guard, "_safehouse_executable", lambda: tmp_path / "safehouse")
    text = shell_guard.execution_envelope_profile(
        "printf probe", tmp_path, tmp_path / "profile.sb", leased=False, policies=policies,
    )
    granted = " ".join(f'(literal "{ssh / name}")' for name in names if name not in folders)
    grants = [line for line in text.splitlines() if line.startswith("(allow file-write* ")]
    assert grants == ([f"(allow file-write* {granted})"] if granted else [])
    for policy in policies:
        assert held(policy.path / ".git") in text.splitlines()


def test_an_unruled_repository_adds_nothing(registered):
    policy = registered(pinned_branch=None, protect_base_checkout=False)
    assert shell_guard.pinned_repo_sandbox_profile("printf probe", str(policy.path), policies=[policy]) == ""


@pytest.mark.integration
@pytest.mark.parametrize("protect_base", [True, False], ids=["protected", "pinned-only"])
@pytest.mark.parametrize("folder", [".git", ".", ".."], ids=["git-folder", "repository", "parent"])
@pytest.mark.parametrize("attack", ["move", "rename", "swap", "other-case", "respell"])
def test_real_folder_cannot_change_its_name(repository_sandbox, folder, attack):
    sandbox = repository_sandbox
    target = (sandbox.repo / folder).resolve()
    config = sandbox.repo / ".git" / "config"
    before = config.read_bytes()
    other = sandbox.root / "other"
    if attack == "swap":
        other.mkdir()
    respelled = target.with_name(target.name.swapcase())
    if attack in ("other-case", "respell") and not respelled.exists():
        pytest.skip("this disk tells letter case apart")
    source = respelled if attack == "other-case" else target
    if attack == "respell":
        other = respelled
    command = {"swap": SWAP, "move": "mv"}.get(attack, RENAME)
    sandbox.denied(f"{command} {shlex.quote(str(source))} {shlex.quote(str(other))}")
    if attack == "respell":
        unchanged(target.name in {entry.name for entry in target.parent.iterdir()}, True)
        return
    unchanged(config.read_bytes() if config.exists() else None, before)
    unchanged(other.exists(), attack == "swap")


@pytest.mark.integration
@pytest.mark.parametrize("protect_base", [True, False], ids=["protected", "pinned-only"])
def test_real_parent_folder_stays_usable(repository_sandbox):
    sandbox = repository_sandbox
    above = shlex.quote(str(sandbox.repo.parent))
    sandbox.allowed(
        f"cd {above} && touch . && chmod 755 . && touch -t 202601010000 . && "
        "mkdir -p sibling/deep && printf x > sibling/file && mv sibling renamed && rm -r renamed"
    )
    sandbox.allowed(f"mkdir -p {above}/other/deep && rm -r {above}/other")


@pytest.mark.integration
@pytest.mark.parametrize("file_instead", [False, True], ids=["gone", "file-instead"])
def test_real_missing_parents_can_be_made_again(repository_sandbox, file_instead):
    sandbox = repository_sandbox
    gone = sandbox.root / "gone" / "deep"
    sandbox.policy = replace(
        sandbox.policy, path=gone / "repo", source_binding_valid=False,
        enforcement_error="source binding 'repo' is missing",
    )
    if file_instead:
        gone.parent.write_text("an ordinary file")
        sandbox.allowed(f"rm {shlex.quote(str(gone.parent))}")
    sandbox.allowed(f"mkdir -p {shlex.quote(str(gone))}")
    sandbox.denied(f"mkdir {shlex.quote(str(gone / 'repo'))}")
    unchanged((gone / "repo").exists(), False)
    sandbox.denied(f"{RENAME} {shlex.quote(str(gone))} {shlex.quote(str(sandbox.root / 'taken'))}")


@pytest.mark.integration
@pytest.mark.parametrize("protect_base", [True, False], ids=["protected", "pinned-only"])
def test_real_git_work_still_succeeds(repository_sandbox):
    sandbox = repository_sandbox
    remote = sandbox.root / "remote.git"
    sandbox.setup_git("clone", "--bare", str(sandbox.repo), str(remote))
    sandbox.setup_git("remote", "add", "origin", str(remote))
    sandbox.setup_git("branch", "next")
    for command in (
        "printf one > one && git add one && git commit -m one",
        "git branch topic && git push origin own",
        "git fetch origin",
    ):
        sandbox.allowed(command)
    sandbox.allowed("printf two > two && git add two && git commit -m two", cwd=sandbox.peer)
    sandbox.allowed("git merge --no-edit own", cwd=sandbox.peer)
    sandbox.allowed("git rebase peer")
    sandbox.allowed("git fetch origin", cwd=sandbox.repo)
    sandbox.allowed("git worktree add .worktrees/next next", cwd=sandbox.repo)
    assert (sandbox.trees / "next" / "base.txt").read_text() == "base\n"
    sandbox.allowed("git worktree remove .worktrees/next", cwd=sandbox.repo)
    unchanged((sandbox.trees / "next").exists(), False)
