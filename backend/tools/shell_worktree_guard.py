"""Refusals and guidance for Git commands on pinned and protected repositories."""

from __future__ import annotations

import logging
import os.path
import shlex
from pathlib import Path

from infra.project_repo_policy import RepoPolicy
from tools.git_branch_options import changes_branch, only_reads_branch
from tools.repo_worktree_guidance import branch_pinned_worktree_guidance
from tools.shell_argv import command_tokens, direct_argv
from tools.sandbox_config import (
    get_allowed_dirs_rw, list_registered_repo_policies, policy_has_verified_worktree,
    registered_repo_for_path, repo_worktree_root,
)
from tools.git_command_shape import (
    _WORKTREE_DIRECT_ERROR, _WORKTREE_MUTATION_ACTIONS, _WORKTREE_PATH_ACTIONS, _direct_git_command,
    _is_allowed_base_fetch, _is_within_path, _registered_repo_for_path, _resolve_literal_path,
    _worktree_add_creates_branch, _worktree_add_creates_tracked_branch, _worktree_path_args,
)

log = logging.getLogger(__name__)


def check_worktree_targets(command: str, cwd: str) -> str | None:
    """Validate the small direct-Git surface granted for pinned repositories.

    This function parses only literal direct Git commands so it does not grow
    into a shell parser. Safehouse remains the backstop for non-literal forms:
    reciprocally verified worktree inventory grants Git metadata independently
    of cwd while later denies keep shared controls protected.
    """
    direct = _direct_git_command(command, cwd)
    if direct is None:
        return _nonliteral_git_error(command, cwd)

    target, subcommand, args = direct
    worktree_mutation = (
        subcommand == "worktree"
        and bool(args)
        and args[0] in _WORKTREE_MUTATION_ACTIONS
    )
    repo_policy = _registered_repo_for_path(target)
    if (
        repo_policy is not None
        and target == repo_policy.path.resolve(strict=False)
        and subcommand == "worktree"
        and bool(args)
        and args[0] in _WORKTREE_PATH_ACTIONS
    ):
        worktree_paths = _worktree_path_args(args[1:])
        if args[0] == "add":
            worktree_paths = worktree_paths[:1]
        for worktree_path in worktree_paths:
            if error := _validate_worktree_target(
                worktree_path,
                str(repo_policy.path),
            ):
                return error
    if (
        repo_policy is not None
        and repo_policy.protect_base_checkout
        and target == repo_policy.path.resolve(strict=False)
        and subcommand == "worktree"
        and bool(args)
        and args[0] == "add"
        and _worktree_add_creates_branch(args)
    ):
        return (
            "Error: new-branch worktrees for a protected base checkout must use "
            "the `worktree_create` tool, which fetches the configured remote "
            "before creating the branch. Raw worktree creation remains available "
            "for unprotected repositories."
        )

    policy = _registered_repo_for_path(target, pinned_only=True)
    if policy is None:
        return None

    if worktree_mutation and target != policy.path.resolve(strict=False):
        return _WORKTREE_DIRECT_ERROR

    if subcommand == "worktree" and args:
        action = args[0]
        if _worktree_add_creates_tracked_branch(args, target):
            return (
                "Error: linked worktree branch creation from a protected base "
                "must use `--no-track` without `--track`; Git otherwise "
                "rewrites shared "
                "repository config after creating the branch. This command "
                "was rejected before Git made any changes. Retry the direct "
                "command as `git worktree add --no-track -b <new-branch> "
                ".worktrees/<slug> <start-point>`."
            )
        if action in _WORKTREE_PATH_ACTIONS:
            worktree_paths = _worktree_path_args(args[1:])
            if action == "add":
                worktree_paths = worktree_paths[:1]
            for worktree_path in worktree_paths:
                if error := _validate_worktree_target(
                    worktree_path,
                    str(policy.path),
                ):
                    return error

    if repo_worktree_root(target, policy.path) is not None:
        return None

    if (
        subcommand == "pull"
        and controlled_fast_forward_policy(
            command,
            cwd,
            policies=[policy],
        )
        is None
    ):
        return (
            "Error: a branch-pinned base checkout only permits the exact "
            "literal `git pull --ff-only` control operation."
        )
    if subcommand != "pull" and changes_branch([subcommand, *args]):
        return f"Error: {branch_pinned_worktree_guidance(policy)}"
    if subcommand == "pull" and args != ["--ff-only"]:
        return (
            "Error: a branch-pinned base checkout only permits "
            "`git pull --ff-only` from its configured upstream."
        )
    if subcommand == "fetch" and not _is_allowed_base_fetch(args, policy.path):
        return (
            "Error: a branch-pinned base checkout only permits `git fetch` "
            "or `git fetch <configured-remote>`."
        )
    return None


def _nonliteral_git_error(command: str, cwd: str) -> str | None:
    """Give direct-command guidance for an obvious ungrantable Git form."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if len(argv) < 2 or Path(argv[0]).name != "git":
        return None
    if (
        argv[1] == "worktree"
        and len(argv) >= 3
        and argv[2] in _WORKTREE_MUTATION_ACTIONS
    ):
        return _WORKTREE_DIRECT_ERROR
    policy = _registered_repo_for_path(Path(cwd), pinned_only=True)
    if (
        policy is not None
        and repo_worktree_root(Path(cwd), policy.path) is None
        and changes_branch(argv[1:])
        and not only_reads_branch(command)
    ):
        return f"Error: {branch_pinned_worktree_guidance(policy)}"
    return None


def controlled_fast_forward_policy(
    command: str,
    cwd: str,
    *,
    policies: list[RepoPolicy] | None = None,
) -> RepoPolicy | None:
    """Return the policy for an exact base ``git pull --ff-only`` request."""
    if direct_argv(command) != ["git", "pull", "--ff-only"]:
        return None
    target = Path(cwd).expanduser().resolve(strict=False)
    policy = registered_repo_for_path(
        target,
        policies=(
            policies if policies is not None else list_registered_repo_policies()
        ),
    )
    if (
        policy is None
        or target != policy.path.resolve(strict=False)
        or not (policy.branch_pinned or policy.protect_base_checkout)
        or not policy.source_binding_valid
        or policy.enforcement_error
    ):
        return None
    return policy


def _validate_worktree_target(target: str, cwd: str) -> str | None:
    p = Path(target).expanduser()
    if not p.is_absolute():
        p = Path(cwd) / p
    try:
        resolved = p.resolve()
    except (OSError, RuntimeError):
        return None

    owner = _registered_repo_for_path(Path(cwd))
    if owner is not None:
        expected = owner.path.resolve(strict=False) / ".worktrees"
        if resolved != expected and _is_within_path(resolved, expected):
            return None
        return (
            "Error: registered-repository worktrees must be created under "
            f"{expected}/<name>."
        )

    for allowed in get_allowed_dirs_rw():
        try:
            resolved.relative_to(allowed.resolve())
            if "/.worktrees/" not in str(resolved) + "/":
                return "Error: worktrees must be created under `<repo>/.worktrees/<slug>`."
            return None
        except ValueError:
            continue

    return "Error: worktrees must be created under `<repo>/.worktrees/<slug>`."


_COMPOSED_SEGMENT_SEPARATORS = frozenset(
    {";", "&&", "||", "|", "|&", "&", "\n"}
)

_CHAINED_BASE_GIT_GUIDANCE = (
    "git works one command at a time on a protected base checkout — rerun as a "
    "single literal git command."
)


def _split_top_level_segments(command: str) -> list[str]:
    """Split a composed command into its top-level command segments.

    Segments are the pieces separated by shell control operators (``&&``,
    ``||``, ``;``, ``|``, ``&``). Quoting is respected via the shared tokenizer.
    This is advisory-only parsing for recovery guidance, never a security
    boundary — Safehouse remains the enforcement backstop.
    """
    tokens = command_tokens(command)
    if not tokens:
        return []
    segments: list[str] = []
    current: list[str] = []
    for token in tokens:
        if token in _COMPOSED_SEGMENT_SEPARATORS:
            if current:
                segments.append(shlex.join(current))
                current = []
            continue
        current.append(token)
    if current:
        segments.append(shlex.join(current))
    return segments


def _segment_is_base_grantable_git(segment: str, cwd: str) -> bool:
    """Return whether one segment is a Git op the base checkout grants alone.

    These are exactly the narrow operations a protected or branch-pinned base
    checkout permits as a single literal command: a bare or configured-remote
    ``git fetch``, ``git pull --ff-only``, and a scoped ``git worktree add``.
    Their presence in a composed command is what makes unchaining the fix.
    """
    direct = _direct_git_command(segment, cwd)
    if direct is None:
        return False
    target, subcommand, args = direct
    policy = _registered_repo_for_path(target)
    if policy is None or not (
        policy.branch_pinned or policy.protect_base_checkout
    ):
        return False
    if not policy.source_binding_valid or policy.enforcement_error:
        return False
    repo = policy.path.resolve(strict=False)
    if repo_worktree_root(target, policy.path) is not None:
        return False
    if subcommand == "fetch" and _is_allowed_base_fetch(args, repo):
        return True
    # Alone, only this exact form run in the base is granted; `git -C <repo> pull` is refused too.
    if direct_argv(segment) == ["git", "pull", "--ff-only"] and target == repo:
        return True
    return (
        subcommand == "worktree"
        and bool(args)
        and args[0] == "add"
        and target == repo
        and not _worktree_add_creates_tracked_branch(args, target)
        and check_worktree_targets(segment, cwd) is None
    )


def _folder_after(segment: str, folder: Path) -> Path | None:
    """Return the folder the next segment runs in; None after a folder change that can't be read."""
    if not {"cd", "pushd", "popd"} & set(command_tokens(segment)):
        return folder
    argv = direct_argv(segment)
    if argv is None or len(argv) != 2 or argv[0] != "cd":
        return None
    target = _resolve_literal_path(argv[1], folder)
    # A ``cd`` to a folder that isn't there fails and leaves the shell where it was.
    # Not ``Path.is_dir``: on Python 3.11 it raises for a folder that can't be looked at.
    return folder if target is not None and not os.path.isdir(target) else target


def _git_open_from_elsewhere(segment: str, folder: Path, start: Path) -> bool:
    """Whether a live worktree already lets this fetch run for a shell started outside the base.

    What was refused was then another part of the command, so the chained-Git
    line would name the wrong cause. A chained ``pull`` or ``worktree add``
    stays refused with a live worktree, because the base's files, index and
    branch stay closed.
    """
    direct = _direct_git_command(segment, str(folder))
    if direct is None or direct[1] != "fetch":
        return False
    policy = _registered_repo_for_path(direct[0])
    if policy is None:
        return False
    repo = policy.path.resolve(strict=False)
    started_in_base = _is_within_path(start, repo) and repo_worktree_root(start, repo) is None
    return not started_in_base and policy_has_verified_worktree(policy, repo)


def chained_base_git_denial_guidance(command: str, cwd: str) -> str | None:
    """Teach the one-literal-command rule for chained Git on a protected base.

    Reads the repository policies and can run Git, so call it off the event loop.

    Verified-worktree inventory grants ordinary Git independently of cwd, so
    this residual guidance is scoped to the base checkout: a composed command
    (never a single literal Git invocation) with at least one Git operation
    that runs in a protected or branch-pinned base checkout, reached from the
    working directory, a ``cd`` or ``git -C``, and that the base checkout
    grants on its own (``fetch`` / ``pull --ff-only`` / ``worktree add``). For
    those, unchaining resolves the denial, so the teaching is accurate. It is
    advisory recovery text appended only after Safehouse has already denied the
    write; it never grants access. The command has run by then, so a path that
    can't be read gives no line instead of an error that would replace its output.
    """
    try:
        return _chained_base_git_line(command, cwd)
    except (OSError, RuntimeError):
        log.warning("Chained-Git guidance skipped: a path in the command can't be read", exc_info=True)
        return None


def _chained_base_git_line(command: str, cwd: str) -> str | None:
    if _direct_git_command(command, cwd) is not None:
        return None
    folder = start = Path(cwd).expanduser().resolve(strict=False)
    for segment in _split_top_level_segments(command):
        if _segment_is_base_grantable_git(segment, str(folder)) and not _git_open_from_elsewhere(
            segment, folder, start
        ):
            return _CHAINED_BASE_GIT_GUIDANCE
        after = _folder_after(segment, folder)
        if after is None:
            return None
        folder = after
    return None
