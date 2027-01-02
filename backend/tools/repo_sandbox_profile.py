"""Per-repository Safehouse rules for pinned and protected repositories."""

from __future__ import annotations

from pathlib import Path
from stat import S_ISDIR

from infra.project_repo_policy import RepoPolicy
from tools.base_git_paths import (
    base_branch_selector_paths, base_git_control_paths, base_git_identity_paths,
)
from tools.sandbox_config import (
    list_registered_repo_policies, list_unsupported_pinned_repos,
    policy_enforceable as _enforceable, policy_has_verified_worktree as _has_verified_worktree,
    policy_verified_worktrees as _verified_worktrees, repo_worktree_root,
)
from tools.sandbox_git import sandbox_literal, worktree_folder_rules, worktree_pointer_rules
from tools.workspace_git_paths import workspace_git_rules
from tools.git_command_shape import (
    _WORKTREE_MUTATION_ACTIONS, _direct_git_command, _is_allowed_base_fetch,
    _registered_repo_for_path, _worktree_add_creates_branch, _worktree_add_creates_tracked_branch,
)


def _sandbox_path(path: Path) -> str:
    return sandbox_literal(path.resolve(strict=False))


def _git_dir_grant(repo: Path) -> str:
    """Return the scoped allow rule for a repository's ``.git`` metadata."""
    return (
        f'(allow file-read* file-write* '
        f'(subpath "{_sandbox_path(repo / ".git")}"))'
    )


def _is_folder(path: Path) -> bool:
    """Whether a folder is there; one that can't be looked at counts as there."""
    try:
        return S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _held_in_place(path: Path) -> str:
    """Refuse to create, remove or rename ``path`` or any folder there is above it.

    The repository's other rules name paths under these folders. The folders' own
    times, mode and attributes stay writable, so ``touch``, ``cp -p`` and
    ``rsync -a`` still work on them. A folder above that is gone may be made again,
    and a file in its place may be removed.
    """
    above = (folder for folder in path.parents if _is_folder(folder))
    folders = " ".join(f'(literal "{sandbox_literal(folder)}")' for folder in (path, *above))
    return f"(deny file-write-create file-write-unlink {folders})"


def _git_folder_rules(repo: Path) -> list[str]:
    """Keep a repository's ``.git`` in place, and its worktree pointer and hooks unwritten."""
    # Any case: a base checkout has no commondir, and a literal rule misses a new spelling.
    any_case = (repo / ".git" / "commondir", repo / ".git" / "hooks")
    return [
        *workspace_git_rules(tuple(path.resolve(strict=False) for path in any_case)),
        _held_in_place(repo / ".git"),
    ]


def pinned_repo_sandbox_profile(
    command: str, cwd: str,
    *,
    grant_policies: list[RepoPolicy] | None = None,
    controlled_policy: RepoPolicy | None = None,
    controlled_operation: str | None = None,
    policies: list[RepoPolicy] | None = None,
) -> str:
    """Build dynamic Safehouse rules for repository pins and protected bases."""
    source_policies = (
        policies if policies is not None else list_registered_repo_policies()
    )
    policies = [
        policy
        for policy in source_policies
        if (
            policy.branch_pinned
            or policy.protect_base_checkout
            or policy.enforcement_error
            or not policy.source_binding_valid
        )
    ]
    if controlled_policy is not None:
        live = [
            policy
            for policy in policies
            if policy.path.resolve(strict=False)
            == controlled_policy.path.resolve(strict=False)
        ]
        if len(live) != 1 or (
            live[0].pinned_branch,
            live[0].protect_base_checkout,
            live[0].enforcement_error,
            live[0].source_binding_valid,
        ) != (
            controlled_policy.pinned_branch,
            controlled_policy.protect_base_checkout,
            controlled_policy.enforcement_error,
            controlled_policy.source_binding_valid,
        ):
            raise ValueError(
                "repository policy changed during controlled fast-forward"
            )
        controlled_policy = live[0]
        if (
            not controlled_policy.source_binding_valid
            or controlled_policy.enforcement_error
        ):
            raise ValueError("repository policy is not enforceable")
    if not policies:
        return ""
    rules: list[str] = []
    grant_repos = {
        policy.path.resolve(strict=False) for policy in (grant_policies or [])
        if policy.source_binding_valid and not policy.enforcement_error
    }
    policy_by_repo: dict[Path, RepoPolicy] = {}
    listed_worktrees: dict[Path, list[Path]] = {}  # unprotected repos only
    for policy in policies:
        repo = policy.path.resolve(strict=False)
        if repo in policy_by_repo:
            continue
        policy_by_repo[repo] = policy
        if not policy.protect_base_checkout:
            listed_worktrees[repo] = _verified_worktrees(policy, repo)
        if (
            policy.protect_base_checkout
            or policy.enforcement_error
            or not policy.source_binding_valid
        ):
            rules.append(f'(deny file-write* (subpath "{_sandbox_path(repo)}"))')
            if _enforceable(policy):
                # One grant at any worktree count; constant denies follow below.
                rules.append(
                    f'(allow file-read* file-write* (subpath "{sandbox_literal(repo / ".worktrees")}"))'
                )
    controlled_identity_write: set[Path] = set()
    worktree_control_repo: Path | None = None
    worktree_add_control_repo: Path | None = None
    if controlled_policy is not None:
        repo = controlled_policy.path.resolve(strict=False)
        if controlled_operation == "fetch":
            rules.append(_git_dir_grant(repo))
        elif controlled_operation == "merge":
            controlled_identity_write.add(repo)
            rules.append(
                f'(allow file-read* file-write* '
                f'(subpath "{_sandbox_path(repo)}"))'
            )
        elif controlled_operation != "query":
            raise ValueError("unsupported controlled fast-forward operation")
    direct = _direct_git_command(command, cwd) if controlled_policy is None else None
    if direct is not None:
        target, subcommand, args = direct
        policy = _registered_repo_for_path(target)
        if policy is not None and not (
            policy.branch_pinned
            or policy.protect_base_checkout
            or policy.enforcement_error
        ):
            policy = None
        if policy is not None and (
            not policy.source_binding_valid or policy.enforcement_error
        ):
            policy = None
        worktree_mutation = subcommand == "worktree" and bool(args) and (
            args[0] in _WORKTREE_MUTATION_ACTIONS
        )
        protected_new_branch = bool(
            policy is not None
            and policy.protect_base_checkout
            and worktree_mutation
            and args[0] == "add"
            and _worktree_add_creates_branch(args)
        )
        grantable_worktree_mutation = (
            worktree_mutation
            and not protected_new_branch
            and not _worktree_add_creates_tracked_branch(args, target)
        )
        if (
            policy is not None
            and repo_worktree_root(target, policy.path) is not None
            and not worktree_mutation
        ):
            repo = policy.path.resolve(strict=False)
            rules.append(_git_dir_grant(repo))
        elif policy is not None:
            repo = policy.path.resolve(strict=False)
            if subcommand == "fetch" and _is_allowed_base_fetch(args, repo):
                rules.append(_git_dir_grant(repo))
            elif grantable_worktree_mutation and target == repo:
                worktree_control_repo = repo
                if args[0] == "add":
                    worktree_add_control_repo = repo
                rules.extend(
                    [
                        _git_dir_grant(repo),
                        f'(allow file-read* file-write* '
                        f'(subpath "{_sandbox_path(repo / ".worktrees")}"))',
                        f'(allow file-read* file-write* '
                        f'(literal "{_sandbox_path(repo)}"))',
                    ]
                )
    elif controlled_policy is None:
        rules.extend(
            _git_dir_grant(repo) for repo, policy in policy_by_repo.items()
            if repo in grant_repos and (_has_verified_worktree(policy, repo) if policy.protect_base_checkout
                                        else bool(listed_worktrees[repo]))
        )
    for policy in policies:
        repo = policy.path.resolve(strict=False)
        protected = base_git_control_paths(repo)
        if repo == worktree_add_control_repo:
            # Git uses this transient lock while populating a linked worktree,
            # even when packed-refs itself is unchanged. The data file remains
            # denied; omitting only its lock avoids false failure diagnostics.
            protected.remove(repo / ".git" / "packed-refs.lock")
        if policy.protect_base_checkout and repo not in controlled_identity_write:
            protected.extend(base_git_identity_paths(repo))
        elif policy.branch_pinned or repo in controlled_identity_write:
            protected.extend(base_branch_selector_paths(repo))
        rules.extend(
            f'(deny file-write* (literal "{_sandbox_path(path)}"))'
            for path in protected
        )
        rules.extend(_git_folder_rules(repo))
        if repo != worktree_control_repo and _enforceable(owner := policy_by_repo[repo]):
            rules.extend(worktree_folder_rules(repo) if owner.protect_base_checkout else worktree_pointer_rules(listed_worktrees[repo]))
    for unsupported in list_unsupported_pinned_repos(policies):
        rules.extend(
            f'(deny file-write* (subpath "{_sandbox_path(root)}"))'
            for root in unsupported.metadata_roots
        )
        rules.extend(_held_in_place(root) for root in unsupported.metadata_roots)
    return "\n".join(rules) + "\n"
