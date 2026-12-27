"""Pins shell guard guidance and refusals for Git commands."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from infra.project_repo_policy import RepoPolicy  # noqa: E402
from tools import git_branch_options, git_command_shape, shell_guard  # noqa: E402
from tools import shell_worktree_guard  # noqa: E402
from tools import repo_sandbox_profile  # noqa: E402
from tools.repo_worktree_guidance import branch_pinned_worktree_guidance  # noqa: E402


def _make_repo(tmp_path: Path, name: str = "app") -> Path:
    repo = tmp_path / "workspace" / "projects" / name / "source" / name
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / ".worktrees").mkdir()
    return repo.resolve()


def _linked_worktree(repo: Path, name: str = "feature") -> Path:
    worktree = repo / ".worktrees" / name
    gitdir = repo / ".git" / "worktrees" / name
    worktree.mkdir(parents=True)
    gitdir.mkdir(parents=True)
    marker = worktree / ".git"
    marker.write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    (gitdir / "gitdir").write_text(f"{marker}\n", encoding="utf-8")
    return worktree


def _register(monkeypatch, *policies: RepoPolicy, remotes=("origin",)) -> None:
    monkeypatch.setattr(
        git_command_shape, "list_registered_repo_policies", lambda: list(policies)
    )
    monkeypatch.setattr(
        git_command_shape, "_configured_remote_names", lambda _repo: set(remotes)
    )
    monkeypatch.setattr(repo_sandbox_profile, "list_unsupported_pinned_repos", lambda _p: [])


def _pinned(monkeypatch, tmp_path, *, protect=True, **kwargs):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", protect, **kwargs)
    _register(monkeypatch, policy)
    return repo, policy


# --- check_worktree_targets: refusal wording ----------------------------------

_FETCH_REFUSAL = (
    "Error: a branch-pinned base checkout only permits `git fetch` "
    "or `git fetch <configured-remote>`."
)
_PULL_REFUSAL = (
    "Error: a branch-pinned base checkout only permits the exact "
    "literal `git pull --ff-only` control operation."
)


@pytest.mark.parametrize("command", ["git fetch --all", "git fetch other"])
def test_pinned_base_fetch_of_other_than_configured_remote_gets_fetch_refusal(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets(command, str(repo)) == _FETCH_REFUSAL


@pytest.mark.parametrize("command", ["git fetch", "git fetch origin"])
def test_pinned_base_allows_bare_and_configured_remote_fetch(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets(command, str(repo)) is None


@pytest.mark.parametrize(
    "command", ["git pull origin main", "git pull", "git pull --rebase"]
)
def test_pinned_base_pull_other_than_exact_fast_forward_gets_pull_refusal(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets(command, str(repo)) == _PULL_REFUSAL


def test_pinned_base_exact_fast_forward_pull_is_allowed(monkeypatch, tmp_path):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets("git pull --ff-only", str(repo)) is None


def test_fast_forward_pull_on_invalid_binding_policy_gets_pull_refusal(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True, source_binding_valid=False)
    _register(monkeypatch, policy)

    assert (
        shell_worktree_guard.check_worktree_targets("git pull --ff-only", str(repo))
        == _PULL_REFUSAL
    )


def test_fast_forward_pull_on_enforcement_error_policy_gets_pull_refusal(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    policy = RepoPolicy("p", "app", repo, "main", True, "layout unsupported")
    _register(monkeypatch, policy)

    assert (
        shell_worktree_guard.check_worktree_targets("git pull --ff-only", str(repo))
        == _PULL_REFUSAL
    )


def test_branch_mutation_on_pinned_base_gets_the_branch_pinned_guidance(
    monkeypatch, tmp_path
):
    repo, policy = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.check_worktree_targets("git switch other", str(repo))
        == f"Error: {branch_pinned_worktree_guidance(policy)}"
    )


# --- check_worktree_targets: scope and precedence ------------------------------


def test_registered_repo_without_pin_gets_no_branch_mutation_guidance(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, RepoPolicy("p", "app", repo, None, False))

    for command in ("git switch other", "git pull origin main", "git fetch --all"):
        assert shell_worktree_guard.check_worktree_targets(command, str(repo)) is None


def test_registered_repo_without_pin_still_rejects_worktree_path_outside_root(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, RepoPolicy("p", "app", repo, None, False))

    error = shell_worktree_guard.check_worktree_targets(
        "git worktree add ../outside -b n", str(repo)
    )

    assert error is not None
    assert "registered-repository worktrees must be created under" in error
    assert "worktree_create" not in error


def test_protected_new_branch_worktree_outside_root_reports_path_error_first(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    error = shell_worktree_guard.check_worktree_targets(
        "git worktree add ../outside -b n", str(repo)
    )

    assert error is not None
    assert ".worktrees" in error
    assert "worktree_create" not in error


def test_protected_new_branch_worktree_inside_root_points_to_worktree_create(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    error = shell_worktree_guard.check_worktree_targets(
        "git worktree add .worktrees/n -b n", str(repo)
    )

    assert error is not None
    assert error.startswith(
        "Error: new-branch worktrees for a protected base checkout must use "
        "the `worktree_create` tool"
    )


def test_git_c_into_linked_worktree_from_base_cwd_is_not_refused(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    worktree = _linked_worktree(repo)

    assert (
        shell_worktree_guard.check_worktree_targets(
            f"git -C {worktree} switch other", str(repo)
        )
        is None
    )


def test_path_qualified_git_composed_worktree_mutation_gets_direct_error(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.check_worktree_targets(
            "./git worktree prune && true", str(repo)
        )
        == shell_worktree_guard._WORKTREE_DIRECT_ERROR
    )


# --- _nonliteral_git_error (through check_worktree_targets) --------------------


def test_unterminated_quote_gets_no_guidance(monkeypatch, tmp_path):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets('git branch "x', str(repo)) is None


@pytest.mark.parametrize(
    "command",
    [
        "git switch x && true",
        "git checkout x; true",
        "./git switch x && true",
        "/usr/bin/git pull && true",
        "git symbolic-ref HEAD refs/heads/x; true",
        "git symbolic-ref HEAD refs/heads/x 2>/dev/null",
        "git branch new-branch && true",
        "git branch new-branch\ntrue",
        # A read first, and the change in a later command.
        "git symbolic-ref HEAD && git switch x",
        "git symbolic-ref HEAD\ngit switch x",
        "git symbolic-ref HEAD && git symbolic-ref HEAD refs/heads/x",
        "git symbolic-ref HEAD | xargs git switch",
        "git symbolic-ref HEAD && (git switch x)",
        "git symbolic-ref HEAD && bash -c 'git switch x'",
        'git symbolic-ref HEAD && echo "$(git switch x)"',
        # A number that is a branch name, not a file descriptor.
        "git branch 5 >/dev/null",
        "git branch '5'>/dev/null",
        "git branch 5 >/dev/null && echo ' 2>x'",
        # An operator that is a branch name, not the end of the command.
        "git branch ';'",
        "git branch \\;",
        "git branch {",
        # Digits a shell does not read as a file descriptor.
        "git branch \u0665>/dev/null",
        "git branch \u0665 2>/dev/null",
        # A change whose Git command is not in the usual position or spelling.
        "git symbolic-ref HEAD && git -C . switch x",
        "git symbolic-ref HEAD && git -c a.b=c switch x",
        "git symbolic-ref HEAD && git --no-pager checkout x",
        "git symbolic-ref HEAD && git --git-dir=.git symbolic-ref HEAD refs/heads/x",
        "git symbolic-ref -dq HEAD && true",
        "git symbolic-ref -mnote HEAD refs/heads/x && true",
        "git symbolic-ref HEAD && g=switch && git $g x",
        "git symbolic-ref HEAD && git sw\\itch x",
        "git symbolic-ref HEAD && git log --output=.git/HEAD",
        "git symbolic-ref HEAD && if true; then git switch x; fi",
        "git symbolic-ref HEAD && echo ref >.git/HEAD",
        # Git can run a program the repository's configuration names.
        "git symbolic-ref HEAD && git diff",
        "git symbolic-ref HEAD && git log -1",
        "git symbolic-ref HEAD && git show",
        "git symbolic-ref HEAD && git status",
        "git symbolic-ref HEAD && git rev-parse :a",
        "git branch --format='%(signature)' && true",
        "git branch --sort=signature && true",
        "git branch --sor signature && true",
        # A listing does so when branch.sort names a signature.
        "git branch && true",
        "git branch | cat",
        "git branch -v 2>/dev/null",
        "git branch --list; true",
        "git symbolic-ref HEAD && git branch",
        "git symbolic-ref HEAD && git branch --list",
        "git symbolic-ref HEAD && git branch --show-current -a",
        # bash's printf can set a variable that later commands depend on.
        "git symbolic-ref HEAD && printf x",
        "git symbolic-ref HEAD && printf -v name x && cat a",
        "git symbolic-ref HEAD | cat && printf %n name",
        # cd changes where later commands run.
        "git symbolic-ref HEAD && cd sub && cat a",
        "git symbolic-ref HEAD ; cd sub ; git branch --show-current",
        # Not known to be a read, so the guidance stays.
        "git symbolic-ref HEAD && git some-alias",
        "git symbolic-ref HEAD && make",
    ],
)
def test_composed_branch_mutation_on_pinned_base_gets_branch_pinned_guidance(
    command, monkeypatch, tmp_path
):
    repo, policy = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.check_worktree_targets(command, str(repo))
        == f"Error: {branch_pinned_worktree_guidance(policy)}"
    )


@pytest.mark.parametrize(
    "command",
    [
        "git branch --list && true",
        "git branch -a | grep x",
        "git status && true",
        "git branch --show-current && git status",
        "git symbolic-ref --short HEAD || git branch --show-current",
        "git symbolic-ref -q --short HEAD || echo 'no branch'",
        'git branch --list "gov/*" && git branch -av',
        "git symbolic-ref HEAD 2>/dev/null | grep -v '2>x' | head -n 5 2>/dev/null",
        *(
            f"{read}{rest}"
            for read in (
                "git symbolic-ref HEAD",
                "git symbolic-ref --short HEAD",
                "git branch --show-current",
            )
            for rest in (
                " && true",
                " || true",
                " | cat",
                " ; true",
                "; true",
                " & true",
                "\ntrue",
                " 2>/dev/null",
                " 2>&1 | cat",
            )
        ),
    ],
)
def test_composed_read_only_commands_on_pinned_base_get_no_guidance(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets(command, str(repo)) is None


def test_composed_branch_mutation_on_repo_without_pin_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, RepoPolicy("p", "app", repo, None, False))

    assert shell_worktree_guard.check_worktree_targets("git switch x && true", str(repo)) is None


def test_composed_branch_mutation_inside_linked_worktree_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    worktree = _linked_worktree(repo)

    assert shell_worktree_guard.check_worktree_targets("git switch x && true", str(worktree)) is None


@pytest.mark.parametrize(
    "action", ["add", "lock", "move", "prune", "remove", "repair", "unlock"]
)
def test_composed_worktree_mutation_gets_direct_error_even_outside_a_repo(
    action, tmp_path
):
    assert (
        shell_worktree_guard.check_worktree_targets(
            f"git worktree {action} x && true", str(tmp_path)
        )
        == shell_worktree_guard._WORKTREE_DIRECT_ERROR
    )


def test_composed_worktree_listing_gets_no_direct_error(monkeypatch, tmp_path):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert shell_worktree_guard.check_worktree_targets("git worktree list && true", str(repo)) is None


# --- branch_mutates -----------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["--delete"],
        ["--force"],
        ["--copy"],
        ["--track"],
        ["--no-track"],
        ["--set-upstream-to=origin/main"],
        ["--unset-upstream"],
        ["--edit-description"],
        ["--create-reflog"],
        ["--recurse-submodules"],
        ["-c"],
        ["-C"],
        ["-d"],
        ["-D"],
        ["-f"],
        ["-t"],
        ["-u"],
        ["-fd"],
        ["new-branch"],
        ["--list", "-d", "x"],
        ["--list", "--delete", "x"],
        ["-a", "-D", "x"],
    ],
)
def test_branch_creating_or_mutating_arguments_are_mutations(args):
    assert git_branch_options.branch_mutates(args) is True


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--all", "feature*"],
        ["--contains", "HEAD"],
        ["--contains=HEAD", "feature*"],
        ["--list"],
        ["--list", "feature*"],
        ["--merged", "main"],
        ["--no-contains", "HEAD"],
        ["--no-merged", "main"],
        ["--no-merged=main"],
        ["--points-at", "HEAD"],
        ["--remotes", "origin/*"],
        ["--show-current"],
        ["--show-current", "x"],
        ["-a", "pattern"],
        ["-r", "origin/*"],
        ["-l", "feature*"],
        ["-av"],
        ["-v"],
    ],
)
def test_branch_query_arguments_are_not_mutations(args):
    assert git_branch_options.branch_mutates(args) is False


# --- chained_base_git_denial_guidance / _segment_is_base_grantable_git ---------


def test_chained_fast_forward_pull_on_pinned_base_gets_chained_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git pull --ff-only && git status", str(repo)
        )
        == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE
    )


def test_chained_fast_forward_pull_aimed_at_a_subdirectory_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    (repo / "sub").mkdir()

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git -C sub pull --ff-only && git status", str(repo)
        )
        is None
    )


def test_chained_command_with_non_git_first_segment_still_gets_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "echo hi && git fetch origin", str(repo)
        )
        == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE
    )


def test_chained_worktree_add_on_unprotected_pinned_base_gets_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path, protect=False)
    monkeypatch.setattr(
        shell_guard.subprocess,
        "run",
        lambda *_a, **_k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
    )

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git worktree add .worktrees/x feature && git status", str(repo)
        )
        == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE
    )


def test_chained_worktree_add_with_new_branch_on_protected_base_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git worktree add -b feature --no-track .worktrees/x main && git status",
            str(repo),
        )
        is None
    )


def test_chained_worktree_add_with_tracked_branch_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path, protect=False)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git worktree add -b feature --track .worktrees/x origin/main && git status",
            str(repo),
        )
        is None
    )


def test_chained_worktree_add_aimed_at_another_directory_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path, protect=False)
    (repo / "sub").mkdir()
    monkeypatch.setattr(
        shell_guard.subprocess,
        "run",
        lambda *_a, **_k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
    )

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            f"git -C {repo / 'sub'} worktree add .worktrees/x feature && git status",
            str(repo),
        )
        is None
    )


def test_chained_git_on_repo_without_pin_or_protection_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, RepoPolicy("p", "app", repo, None, False))

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git fetch origin && git status", str(repo)
        )
        is None
    )


@pytest.mark.parametrize(
    "policy_kwargs",
    [{"source_binding_valid": False}, {"enforcement_error": "layout unsupported"}],
)
def test_chained_git_on_unenforceable_policy_gets_no_guidance(
    policy_kwargs, monkeypatch, tmp_path
):
    repo = _make_repo(tmp_path)
    _register(monkeypatch, RepoPolicy("p", "app", repo, "main", True, **policy_kwargs))

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git fetch origin && git status", str(repo)
        )
        is None
    )


def test_chained_git_from_inside_a_linked_worktree_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    worktree = _linked_worktree(repo)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            "git fetch origin && git status", str(worktree)
        )
        is None
    )


@pytest.mark.parametrize(
    "command",
    [
        "cd {repo} && git fetch origin",
        "cd {repo}; git fetch origin",
        "cd {repo}/.. && cd app && git fetch origin",
        "cd {repo} && git pull --ff-only",
        "git -C {repo} fetch origin && git status",
        "cd {repo} && cd /nonexistent; git fetch origin",
    ],
)
def test_chained_git_that_reaches_the_base_from_another_folder_gets_guidance(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            command.format(repo=repo), str(elsewhere)
        )
        == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE
    )


@pytest.mark.parametrize(
    "command",
    [
        "cd {elsewhere} && git fetch origin",
        "cd {worktree} && git fetch origin",
        "cd $REPO && git fetch origin",
        "cd - && git fetch origin",
        "cd && git fetch origin",
        'cd "$(mktemp -d)" && git fetch origin',
        "cd {elsewhere} 2>/dev/null && git fetch origin",
        "(cd {elsewhere} && true) && git fetch origin",
        "pushd {elsewhere} && git fetch origin",
        "cd {repo} && git commit -m x",
        "git -C {repo} pull --ff-only && git log",
    ],
)
@pytest.mark.parametrize("start", ["base", "elsewhere"])
def test_chained_git_that_leaves_the_base_or_is_not_granted_there_gets_no_guidance(
    command, start, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    # A live worktree alone silences the line from elsewhere, so only its own row has one.
    worktree = _linked_worktree(repo) if "{worktree}" in command else None
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            command.format(repo=repo, worktree=worktree, elsewhere=elsewhere),
            str({"base": repo, "elsewhere": elsewhere}[start]),
        )
        is None
    )


@pytest.mark.parametrize(
    "command",
    ["cd {repo} && git fetch origin", "git -C {repo} fetch origin && touch /etc/x"],
)
def test_chained_git_a_live_worktree_already_allows_gets_no_guidance_from_elsewhere(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    worktree = _linked_worktree(repo)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    for start in (elsewhere, worktree):
        assert (
            shell_worktree_guard.chained_base_git_denial_guidance(
                command.format(repo=repo), str(start)
            )
            is None
        )


@pytest.mark.parametrize(
    "command",
    [
        "cd {repo} && git pull --ff-only",
        "cd {repo} && git worktree add --detach .worktrees/y",
        "cd {repo} && git fetch origin && git pull --ff-only",
    ],
)
def test_chained_git_a_live_worktree_does_not_open_gets_guidance_from_elsewhere(
    command, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    _linked_worktree(repo)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            command.format(repo=repo), str(elsewhere)
        )
        == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE
    )


@pytest.mark.parametrize("protect", [True, False])
@pytest.mark.parametrize("target", ["{outside}/y", "y", "~no-such-user-here/y"])
@pytest.mark.parametrize("start", ["base", "elsewhere"])
def test_chained_worktree_add_refused_on_its_own_too_gets_no_guidance(
    start, target, protect, monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path, protect=protect)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    add = f"git worktree add --detach {target.format(outside=tmp_path)}"

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            f"cd {repo} && {add}", str({"base": repo, "elsewhere": elsewhere}[start])
        )
        is None
    )


@pytest.mark.parametrize("folder", ["closed/inner", "x" * 300])
def test_a_folder_that_cannot_be_looked_at_counts_as_one_the_shell_did_not_enter(
    folder, monkeypatch, tmp_path
):
    """``Path.is_dir`` raises for both on Python 3.11, which a source install runs."""
    repo, _ = _pinned(monkeypatch, tmp_path)
    closed = tmp_path / "closed"
    (closed / "inner").mkdir(parents=True)
    closed.chmod(0)
    try:
        teaching = shell_worktree_guard.chained_base_git_denial_guidance(
            f"cd {tmp_path / folder}; git fetch origin", str(repo)
        )
    finally:
        closed.chmod(0o700)

    assert teaching == shell_worktree_guard._CHAINED_BASE_GIT_GUIDANCE


def test_chained_segment_aimed_into_a_linked_worktree_gets_no_guidance(
    monkeypatch, tmp_path
):
    repo, _ = _pinned(monkeypatch, tmp_path)
    worktree = _linked_worktree(repo)

    assert (
        shell_worktree_guard.chained_base_git_denial_guidance(
            f"git -C {worktree} fetch origin && git status", str(repo)
        )
        is None
    )
