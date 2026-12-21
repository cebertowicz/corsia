"""How ``git branch`` reads its own options.

Git accepts any prefix of a long option that names exactly one of them, so an
abbreviation such as ``--unset-up`` is the option ``--unset-upstream``. This
module resolves option names that way instead of comparing them exactly.
"""

from __future__ import annotations

# Every long option git branch accepts, as git 2.53.1 lists them.
BRANCH_LONG_OPTIONS: frozenset[str] = frozenset({
    "--verbose", "--quiet", "--track", "--set-upstream", "--set-upstream-to",
    "--unset-upstream", "--color", "--remotes", "--contains", "--no-contains",
    "--with", "--without", "--abbrev", "--all", "--delete", "--move",
    "--omit-empty", "--copy", "--list", "--show-current", "--create-reflog",
    "--edit-description", "--force", "--merged", "--no-merged", "--column",
    "--sort", "--points-at", "--ignore-case", "--recurse-submodules",
    "--format", "--no-verbose", "--no-quiet", "--no-track", "--no-set-upstream",
    "--no-set-upstream-to", "--no-unset-upstream", "--no-color", "--no-abbrev",
    "--no-delete", "--no-move", "--no-omit-empty", "--no-copy", "--no-list",
    "--no-show-current", "--no-create-reflog", "--no-edit-description",
    "--no-force", "--no-column", "--no-sort", "--no-points-at",
    "--no-ignore-case", "--no-recurse-submodules", "--no-format",
})

MUTATING_LONG_OPTIONS: frozenset[str] = frozenset({
    "--copy", "--create-reflog", "--delete", "--edit-description", "--force",
    "--move", "--no-track", "--recurse-submodules", "--set-upstream",
    "--set-upstream-to", "--track", "--unset-upstream",
})

QUERY_LONG_OPTIONS: frozenset[str] = frozenset({
    "--all", "--contains", "--format", "--list", "--merged", "--no-contains",
    "--no-merged", "--points-at", "--remotes", "--show-current", "--sort",
    "--with", "--without",
})

MUTATING_SHORT_FLAGS = "cCdDfmMtu"
QUERY_SHORT_FLAGS = "alr"


def resolve_long_option(arg: str) -> str | None:
    """Return the option ``arg`` names, or None when it names none or several."""
    name = arg.partition("=")[0]
    if name in BRANCH_LONG_OPTIONS:
        return name
    matches = [
        option for option in BRANCH_LONG_OPTIONS if option.startswith(name)
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _mutates_option(arg: str) -> bool:
    """Return whether one option token asks git to change a branch."""
    if arg.startswith("--"):
        name = resolve_long_option(arg)
        return name is None or name in MUTATING_LONG_OPTIONS
    if arg.startswith("-"):
        return any(flag in arg[1:] for flag in MUTATING_SHORT_FLAGS)
    return False


def _queries_option(arg: str) -> bool:
    """Return whether one option token asks git only to list or inspect."""
    if arg.startswith("--"):
        name = resolve_long_option(arg)
        return name is not None and name in QUERY_LONG_OPTIONS
    if arg.startswith("-"):
        return any(flag in arg[1:] for flag in QUERY_SHORT_FLAGS)
    return False


def _options_end(args: list[str]) -> int:
    """Return where the option tokens stop: at ``--``, or at the end."""
    if "--" in args:
        return args.index("--")
    return len(args)


def _has_positional(args: list[str], end: int) -> bool:
    """Return whether git sees a branch name among the positional tokens."""
    if any(not arg.startswith("-") for arg in args[:end]):
        return True
    return end + 1 < len(args)


def branch_mutates(args: list[str]) -> bool:
    """Return whether ``git branch`` creates or otherwise mutates a branch."""
    if not args:
        return False
    end = _options_end(args)
    options = args[:end]
    if any(_mutates_option(arg) for arg in options):
        return True
    if any(_queries_option(arg) for arg in options):
        return False
    return _has_positional(args, end)
