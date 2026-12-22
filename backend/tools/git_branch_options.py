"""Which Git commands change the checked-out branch, or any branch.

Git reads the arguments of ``git branch`` left to right: an option may take the
next word as its value, a later option may undo an earlier one, and any prefix
of a long option that names exactly one of them is that option. This module
reads them in the same order.
"""

from __future__ import annotations

import re
import shlex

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

SHORT_OPTIONS: dict[str, str] = {
    "a": "--all", "c": "--copy", "C": "--copy", "d": "--delete",
    "D": "--delete", "f": "--force", "i": "--ignore-case", "l": "--list",
    "m": "--move", "M": "--move", "q": "--quiet", "r": "--remotes",
    "t": "--track", "u": "--set-upstream-to", "v": "--verbose",
}

MUTATING_OPTIONS: frozenset[str] = frozenset({
    "--copy", "--create-reflog", "--delete", "--edit-description", "--force",
    "--move", "--no-track", "--recurse-submodules", "--set-upstream",
    "--set-upstream-to", "--track", "--unset-upstream",
})

# With one of these, git lists or stops with an error; it never creates the
# branch a bare name would. --sort and --format are not among them.
LISTING_OPTIONS: frozenset[str] = frozenset({
    "--all", "--contains", "--list", "--merged", "--no-contains", "--no-merged",
    "--points-at", "--remotes", "--show-current", "--with", "--without",
})
UNDOES_LISTING: dict[str, str] = {
    "--no-list": "--list", "--no-points-at": "--points-at",
    "--no-show-current": "--show-current",
}

# Written without "=", these take the next word as their value, whatever it is.
TAKES_NEXT_WORD: frozenset[str] = frozenset({
    "--contains", "--format", "--merged", "--no-contains", "--no-merged",
    "--points-at", "--sort", "--with", "--without",
})

END_OF_OPTIONS: frozenset[str] = frozenset({"--", "--end-of-options"})

# Git answers these and exits before it acts on anything else.
ANSWERED_AT_ONCE: frozenset[str] = frozenset({
    "-h", "--help", "--help-all", "--git-completion-helper",
    "--git-completion-helper-all",
})

# ``only_reads_branch`` clears a line only when it is made of these pieces.
# Whatever else means something to a shell (expansion, substitution, escapes,
# comments, groups, other redirections) does not match.
_LINE_PIECE_RE = re.compile(
    r"""(?P<blank>[ \t]+)
    |(?P<quiet>(?<![^ \t])(?:(?:[12]?|&)>[ \t]*/dev/null|2>&1)(?=[ \t\n;&|]|\Z))
    |(?P<end>&&|\|\||[;&|\n])
    |(?P<word>(?:[A-Za-z0-9_./:=,@%+^-]|'[^'\n]*'|"[^"$`\\!\n]*")+(?=[ \t\n;&|]|\Z))
    """,
    re.VERBOSE,
)
# Options that only choose which branches ``git branch`` prints. ``--format`` and
# ``--sort`` can name a signature, which Git checks by running another program.
_PLAIN_LISTING_OPTIONS: frozenset[str] = frozenset({
    "--all", "--list", "--remotes", "--show-current", "--verbose",
})
# Programs that neither write a file nor run another program.
_READING_PROGRAMS: frozenset[str] = frozenset({
    "cat", "cd", "cut", "echo", "false", "grep", "head", "ls", "printf",
    "pwd", "tail", "tr", "true", "wc",
})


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


def _options_named_by(arg: str) -> list[str | None]:
    """Return each option one token names; None stands for one git rejects."""
    if arg.startswith("--"):
        return [resolve_long_option(arg)]
    return [SHORT_OPTIONS.get(flag) for flag in arg[1:]]


def branch_mutates(args: list[str]) -> bool:
    """Return whether ``git branch`` creates or otherwise mutates a branch.

    An option git rejects counts as a change: nothing is known about it.
    """
    listing: set[str] = set()
    names_branch = False
    words = iter(args)
    for arg in words:
        if arg in ANSWERED_AT_ONCE:
            return False
        if arg in END_OF_OPTIONS:
            names_branch = names_branch or next(words, None) is not None
            break
        if arg == "-" or not arg.startswith("-"):
            names_branch = True
            continue
        options = _options_named_by(arg)
        if any(option is None or option in MUTATING_OPTIONS for option in options):
            return True
        listing.update(LISTING_OPTIONS.intersection(options))
        listing.difference_update(
            UNDOES_LISTING[option] for option in options if option in UNDOES_LISTING
        )
        if "=" not in arg and options[0] in TAKES_NEXT_WORD:
            next(words, None)
    return names_branch and not listing


def symbolic_ref_mutates_head(args: list[str]) -> bool:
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


def changes_branch(args: list[str]) -> bool:
    """Whether ``git`` with these arguments changes a branch or ``HEAD``."""
    if not args:
        return False
    return (
        args[0] in {"pull", "checkout", "switch"}
        or (args[0] == "branch" and branch_mutates(args[1:]))
        or (args[0] == "symbolic-ref" and symbolic_ref_mutates_head(args[1:]))
    )


def _is_known_read(words: list[str]) -> bool:
    """Whether one simple command is a form listed here as a read.

    ``branch`` and ``symbolic-ref`` are the only Git commands listed. Others
    that change no branch, such as ``diff``, ``log`` and ``status``, can run
    programs the repository's configuration names.
    """
    program, *args = words
    if program != "git":
        return program in _READING_PROGRAMS
    if not args:
        return False
    subcommand, *rest = args
    if subcommand == "branch":
        options = {
            option
            for arg in rest if arg.startswith("-")
            for option in _options_named_by(arg)
        }
        return options <= _PLAIN_LISTING_OPTIONS and not branch_mutates(rest)
    if subcommand == "symbolic-ref":
        # One name is read; a second would be written to it.
        names = [arg for arg in rest if arg not in {"-q", "--quiet", "--short"}]
        return len(names) == 1 and not names[0].startswith("-")
    return False


def only_reads_branch(command: str) -> bool:
    """Whether every command in a composed line is known to be a read.

    ``changes_branch`` on the whole line counts ``&& true`` or ``| cat`` as
    Git arguments. This clears such a line only when all of it is listed
    above; anything unfamiliar is not a read.
    """
    commands: list[list[str]] = [[]]
    position = 0
    while position < len(command):
        piece = _LINE_PIECE_RE.match(command, position)
        if piece is None:
            return False
        if piece.lastgroup == "word":
            commands[-1].extend(shlex.split(piece.group()))
        elif piece.lastgroup == "end":
            commands.append([])
        position = piece.end()
    return all(_is_known_read(words) for words in commands if words)
