"""Git command shape for the shell guard: worktree and branch arguments, literal paths, and configured remotes."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools.git_branch_options import branch_mutates as _branch_mutates
from tools.shell_argv import direct_argv
from tools.sandbox_config import list_registered_repo_policies, registered_repo_for_path

_WORKTREE_FLAGS_WITH_VALUE = {
    "-b",
    "-B",
    "--expire",
    "--reason",
}
_WORKTREE_MUTATION_ACTIONS = {
    "add",
    "lock",
    "move",
    "prune",
    "remove",
    "repair",
    "unlock",
}
_WORKTREE_PATH_ACTIONS = _WORKTREE_MUTATION_ACTIONS - {"prune"}
_WORKTREE_DIRECT_ERROR = (
    "Error: use a direct git worktree command with the tool's working "
    "directory set to the owning repository."
)


_SAFE_DIRECT_BRANCH_FLAGS = {"--no-pager"}


def _worktree_add_creates_branch(args: list[str]) -> bool:
    """Return whether worktree creation requests a new local branch."""
    if not args or args[0] != "add":
        return False
    return any(
        not option.startswith("--")
        and option.startswith("-")
        and any(flag in option[1:] for flag in "bB")
        for option in args[1:]
    )


def _worktree_add_creates_tracked_branch(
    args: list[str],
    repo: Path | None = None,
) -> bool:
    """Return whether worktree creation can rewrite shared branch config."""
    if not args or args[0] != "add":
        return False
    options = args[1:]
    creates_branch = _worktree_add_creates_branch(args)
    explicitly_tracks = any(
        option.startswith("--t")
        or option.startswith("--g")
        for option in options
    )
    if explicitly_tracks:
        return True
    if creates_branch:
        return "--no-track" not in options
    if any(option in {"-d", "--detach", "--orphan"} for option in options):
        return False

    operands = _worktree_path_args(options)
    if len(operands) < 2 or repo is None:
        # Path-only adds may create and track a branch when guessRemote is set
        # in repository config. Require an explicit, existing local branch.
        return True
    branch = operands[1]
    branch_ref = branch if branch.startswith("refs/heads/") else (
        f"refs/heads/{branch}"
    )
    try:
        return subprocess.run(
            [
                "git", "-C", str(repo), "show-ref", "--verify", "--quiet",
                branch_ref,
            ],
            check=False,
            capture_output=True,
        ).returncode != 0
    except OSError:
        return True


def _direct_branch_mutation(subcommand: str, args: list[str]) -> bool:
    """Return whether a literal direct command changes base branch identity."""
    if subcommand in {"checkout", "switch"}:
        return True
    if subcommand == "branch":
        return _branch_mutates(args)
    if subcommand == "symbolic-ref":
        return _symbolic_ref_mutates_head(args)
    return False


def _resolve_literal_path(raw_path: str, cwd: Path | None) -> Path | None:
    if raw_path == "-" or any(
        marker in raw_path for marker in ("$", "`", "*", "?", "[", "]", "{")
    ):
        return None
    try:
        path = Path(raw_path).expanduser()
    except (KeyError, RuntimeError):
        return None
    if not path.is_absolute():
        if cwd is None:
            return None
        path = cwd / path
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None


def _symbolic_ref_mutates_head(args: list[str]) -> bool:
    """Return whether ``git symbolic-ref`` writes or deletes ``HEAD``."""
    positionals: list[str] = []
    delete = False
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            positionals.extend(args[i + 1:])
            break
        if token in {"-m", "--message"}:
            i += 2
            continue
        if token.startswith("--message="):
            i += 1
            continue
        if token == "-d" or (
            token.startswith("--") and "--delete".startswith(token)
        ):
            delete = True
            i += 1
            continue
        if token.startswith("-"):
            i += 1
            continue
        positionals.append(token)
        i += 1
    return bool(positionals) and positionals[0] == "HEAD" and (
        delete or len(positionals) >= 2
    )


def _registered_repo_for_path(path: Path, *, pinned_only: bool = False):
    """Resolve against this module's policy seam for testable shell guards."""
    return registered_repo_for_path(
        path,
        pinned_only=pinned_only,
        policies=list_registered_repo_policies(),
    )


def _is_within_path(path: Path, base: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(base.resolve(strict=False))
        return True
    except ValueError:
        return False


def _worktree_path_args(args: list[str]) -> list[str]:
    """Return literal worktree path arguments, skipping known option values."""
    paths: list[str] = []
    j = 0
    while j < len(args):
        a = args[j]
        if a.startswith("-"):
            bundled_branch_needs_value = (
                not a.startswith("--")
                and any(flag in a[1:] for flag in "bB")
                and a[-1] in "bB"
            )
            if a in _WORKTREE_FLAGS_WITH_VALUE or bundled_branch_needs_value:
                j += 2
            else:
                j += 1
        else:
            paths.append(a)
            j += 1
    return paths


def _direct_git_command(
    command: str,
    cwd: str,
) -> tuple[Path, str, list[str]] | None:
    """Return a literal direct Git target, subcommand, and arguments."""
    argv = direct_argv(command)
    if not argv or argv[0] != "git" or "$" in command:
        return None
    target = Path(cwd).resolve(strict=False)
    i = 1
    while i < len(argv):
        token = argv[i]
        if token == "-C" and i + 1 < len(argv):
            resolved = _resolve_literal_path(argv[i + 1], target)
            if resolved is None:
                return None
            target = resolved
            i += 2
            continue
        if token in _SAFE_DIRECT_BRANCH_FLAGS:
            i += 1
            continue
        if token.startswith("-"):
            return None
        return target, token, argv[i + 1:]
    return None


def _is_allowed_base_fetch(args: list[str], repo: Path) -> bool:
    """Return whether pinned-base fetch args are bare or a configured remote."""
    return not args or (
        len(args) == 1 and args[0] in _configured_remote_names(repo)
    )


def _configured_remote_names(repo: Path) -> set[str]:
    """Return remote names configured in ``repo``'s own local Git config.

    Uses ``--local`` (not ``git remote``/``--includes`` alone) so a remote
    defined only in the user's global or system Git config can't be treated
    as configured for this repo; ``--includes`` still follows this repo's
    own ``include.path``/``includeIf`` directives.
    """
    try:
        result = subprocess.run(
            [
                "git", "config", "--local", "--includes",
                "--get-regexp", r"^remote\..*\.url$",
            ],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode not in (0, 1):
        return set()
    names: set[str] = set()
    for line in result.stdout.splitlines():
        key = line.split(" ", 1)[0]
        if key.startswith("remote.") and key.endswith(".url"):
            names.add(key[len("remote."):-len(".url")])
    return names
