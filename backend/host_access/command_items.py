"""Saved items in a host-access command: the two forms a command may use, and the lease's list of them.

A host-access command uses a saved item (a Settings › Credentials entry) only as the exact text
``"$(corsia item NAME)"``: its own double quotes, with nothing else inside them or inside the ``$( )``. NAME is
the entry's short name (``key_store.NAME_PATTERN``). The text may stand anywhere in the command, as a whole word or
joined to other text in one word (``--password="$(corsia item NAME)"``, ``VAR="$(corsia item NAME)"``); any
other text naming ``corsia item`` is refused.

The one other form gives the value to a program's input: exactly ``printf '%s' "$(corsia item NAME)" | PROGRAM``
(or ``'%s\\n'``), with the bare ``printf`` builtin as the first word of a pipeline, that one argument after the
format, and ``|`` straight into the program. The builtin runs inside the shell and starts no program, so in this
form the value never enters any process's argument list. A part that carries an item and names ``printf`` any
other way (a path, ``command``, ``env``, ``builtin``, a prefix assignment, more arguments, no pipe, ``|&``, a pipe
into ``tee``, ``xargs`` or a second ``printf``) is refused. So that ``printf`` stays the builtin, a command that
carries an item is also refused when a part's command word is ``enable`` or ``alias`` or defines a function named
``printf``. That check reads simple command words; it doesn't parse all of bash, so a rebinding it misses (after
``time -p``, inside a ``case`` arm, in ``eval`` or ``bash -c`` text) is left to the reviewer rule. At worst such a
rebinding puts the value in a process's argument list, as the argument form already does.

A command that uses an item can't redirect output to a file (descriptor duplication such as ``2>&1`` and
``/dev/null`` are fine), since CORSIA hides the value only in what the command returns. Anything else it does with
the value (printing it, other pipes, a here-string, reshaping it) is left to the reviewer rule (``review_policy``),
not this guard.

The lease application lists each item a command may use (``saved_items``); the person approves that list, and the
command's own socket gives only the items both the command and the list name. Nothing here reads a value.
"""

from __future__ import annotations

import re
from typing import Any

from host_access.shell_credential_positions import plain_word_indices
from host_access.shell_view import shell_words, split_heredocs
from infra.host_access_lease_types import MAX_SAVED_ITEMS
from infra.key_store_names import NAME_PATTERN

_NAME = NAME_PATTERN.pattern.removeprefix("^").removesuffix("$")
#: The substitution itself, as the command guard strips it before refusing any other ``$(``.
SUBSTITUTION_RE = re.compile(r"\$\(corsia item (" + _NAME + r")\)")
_QUOTED_RE = re.compile(r'"\$\(corsia item (' + _NAME + r')\)"')
_ANY_USE_RE = re.compile(r"corsia\s+item\b")
#: Operators that send a stream to the word after them. ``>&`` to a descriptor (``2>&1``, ``>&2``, ``2>&-``)
#: duplicates or closes one instead; ``1>`` and ``2>`` split into the descriptor and ``>``.
_TO_TARGET = frozenset({">", ">>", ">|", "&>", "&>>", "<>", ">&"})
_DESCRIPTOR_RE = re.compile(r"[0-9]+-?|-")
_DISCARD = "/dev/null"
#: The input form: ``printf FORMAT ITEM |``, FORMAT as written.
_FORMATS = frozenset({"'%s'", "'%s\\n'"})
_PIPES = frozenset({"|", "|&"})
_NOT_RECEIVER = frozenset({"printf", "tee", "xargs"})
#: Commands that would make ``printf`` something other than the builtin.
_REBINDS = frozenset({"enable", "alias"})
#: Words that may come before a part's command word: grouping, keywords, and the builtins that run the next word.
_LEADING = frozenset({"(", "{", "!", "if", "then", "else", "elif", "while", "until", "do", "time"})
_RUNNERS = frozenset({"builtin", "command"})
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?\+?=")

_SHAPE = "saved_items must be an array of Settings › Credentials item names"
_TOO_MANY = f"saved_items lists at most {MAX_SAVED_ITEMS} items."
_NOT_HOST = ("Saved items reach only host-access commands. Ask for host access with {name} in saved_items, "
             "then run this command with host: true.")
_FOREGROUND = ("A command that uses a saved item runs only in the foreground, so CORSIA can hide the value in "
               "its output. Run it again without background or long_running.")
_FORM = ('Write a saved item exactly as "$(corsia item NAME)", in its own double quotes with nothing else inside '
         'them, for example --token "$(corsia item NAME)" or --password="$(corsia item NAME)". To give it to a '
         'program\'s input instead, write exactly printf \'%s\' "$(corsia item NAME)" | PROGRAM, with the bare '
         "printf first and the pipe straight into the program; then the value never enters any process's argument "
         "list. Any other use of corsia item, or of printf with one, is refused.")
_TO_FILE = ("A command that uses a saved item can't write its output to a file; CORSIA hides the value only in "
            "what it returns to you. Drop the redirect.")
_UNLISTED = ("This host access doesn't list the saved item {name}. Ask for host access that lists it in "
             "saved_items.")


def substitutions(command: str) -> tuple[str, ...]:
    """The item names the command uses in the exact quoted form, each once, in order."""
    return tuple(dict.fromkeys(_QUOTED_RE.findall(command)))


def stray_use(command: str) -> bool:
    """Whether the command runs ``corsia item`` anywhere other than the exact quoted form."""
    return _ANY_USE_RE.search(_QUOTED_RE.sub("", command)) is not None


def writes_to_file(command: str) -> bool:
    """Whether the command redirects a stream to a file: to any target but a descriptor or ``/dev/null``.

    Only an operator written plainly counts, so a quoted ``">"`` stays an argument; when the as-written split
    doesn't line up word for word, every word counts as plain. Here-document bodies are left out when their extent
    is exact. Text that doesn't split as shell counts as writing if it holds any ``>``.
    """
    split = split_heredocs(command)
    shell = split[0] if split else command
    try:
        words = shell_words(shell)
    except ValueError:
        return ">" in shell
    plain = plain_word_indices(shell, words) or frozenset(range(len(words)))
    for index, word in enumerate(words):
        if index not in plain or word not in _TO_TARGET:
            continue
        target = words[index + 1] if index + 1 < len(words) else ""
        if target == _DISCARD or (word == ">&" and _DESCRIPTOR_RE.fullmatch(target)):
            continue
        return True
    return False


def _name(word: str) -> str:
    """The command a word would run: its last path part, after any opening ``(`` or ``{``."""
    return word.lstrip("({").rsplit("/", 1)[-1]


def _parts(written: tuple[str, ...]) -> list[tuple[int, int]]:
    """Each simple command's ``[start, end)`` span in the as-written words, split at ``;``, ``&``, ``|`` runs."""
    spans, start = [], 0
    for index, word in enumerate(written):
        if word and set(word) <= set(";&|"):
            spans.append((start, index))
            start = index + 1
    spans.append((start, len(written)))
    return spans


def _command_words(part: tuple[str, ...]) -> list[tuple[int, str]]:
    """The ``(index, name)`` of each word in a part that bash would run as a command.

    That is the first word after any grouping, keyword or prefix assignment, and, when it is ``builtin`` or
    ``command``, the first word after it and its options too.
    """
    found: list[tuple[int, str]] = []
    index = 0
    while index < len(part) and (part[index] in _LEADING or _ASSIGNMENT_RE.match(part[index])):
        index += 1
    while index < len(part):
        name = _name(part[index])
        found.append((index, name))
        if name not in _RUNNERS:
            break
        index += 1
        while index < len(part) and part[index].startswith("-"):
            index += 1
    return found


def rebinds_printf(command: str) -> bool:
    """Whether a part's command word runs ``enable`` or ``alias``, or defines a function named ``printf``.

    Best effort, not a bash parser (see the module docstring). Read from each part's command words, so an argument
    that only contains the text (``--feature enable``) doesn't count. Text that doesn't split as shell counts when
    it holds ``enable``, ``alias`` or ``printf`` followed by ``(`` or preceded by ``function``.
    """
    split = split_heredocs(command)
    shell = split[0] if split else command
    try:
        written, read = shell_words(shell, posix=False), shell_words(shell)
    except ValueError:
        return re.search(r"\b(enable|alias)\b|\bprintf\s*\(|\bfunction\s+printf\b", shell) is not None
    if len(written) != len(read):
        read = written
    for start, end in _parts(written):
        part = read[start:end]
        for index, name in _command_words(part):
            following = part[index + 1] if index + 1 < len(part) else ""
            if name in _REBINDS or name.startswith("printf(") or (name == "printf" and following.startswith("(")):
                return True
            if name == "function" and re.fullmatch(r"printf(\(.*|\{.*)?", _name(following)):
                return True
    return False


def loose_input_form(command: str) -> bool:
    """Whether a part that carries an item names ``printf`` in anything but the exact input form.

    Exact: the part is ``printf``, a listed FORMAT and the quoted item, all as written; no pipe feeds it; ``|`` follows
    it; and the next part, the program, names neither ``tee`` nor ``printf``. Text that doesn't split as shell, or
    whose as-written split doesn't line up, counts as loose when it holds ``printf`` at all.
    """
    split = split_heredocs(command)
    shell = split[0] if split else command
    try:
        written, read = shell_words(shell, posix=False), shell_words(shell)
    except ValueError:
        return "printf" in shell
    if len(written) != len(read):
        return "printf" in shell
    spans = _parts(written)
    for position, (start, end) in enumerate(spans):
        if not any(_QUOTED_RE.search(word) for word in written[start:end]):
            continue
        if not any(_name(word) == "printf" for word in read[start:end]):
            continue
        before = written[start - 1] if start else ""
        after = written[end] if end < len(written) else ""
        receiver = read[slice(*spans[position + 1])] if position + 1 < len(spans) else ()
        words = written[start:end]
        exact = (len(words) == 3 and words[0] == "printf" and words[1] in _FORMATS
                 and _QUOTED_RE.fullmatch(words[2]) is not None and before not in _PIPES and after == "|"
                 and bool(receiver) and not any(_name(word) in _NOT_RECEIVER for word in receiver))
        if not exact:
            return True
    return False


def refusal_before_lease(command: str, *, host: bool, background: bool, long_running: bool) -> str | None:
    """Why a bash call can't use a saved item whatever its lease lists, or None.

    An ordinary (protected) shell never gets a value; a host command must use the exact form, run in the
    foreground, where its output is blanked before anything reads it, and keep that output out of files.
    """
    names = substitutions(command)
    if not host:
        return _NOT_HOST.format(name=names[0]) if names else None
    if stray_use(command) or (names and (loose_input_form(command) or rebinds_printf(command))):
        return _FORM
    if names and (background or long_running):
        return _FOREGROUND
    if names and writes_to_file(command):
        return _TO_FILE
    return None


def unlisted(command: str, lease: dict[str, Any]) -> str | None:
    """Why a host command can't run under this lease: it uses a saved item the lease doesn't list; else None."""
    listed = {entry.get("name") for entry in lease.get("saved_items") or []}
    missing = [name for name in substitutions(command) if name not in listed]
    return _UNLISTED.format(name=missing[0]) if missing else None


def declared(thread_id: str, raw: object) -> list[dict[str, Any]]:
    """The application's ``saved_items`` as ``{name, label}``, each once, sorted by name; [] when none are named.

    Each name must be a saved item the thread may use now (the fills' own check, which also refuses a saved login).
    A refusal is a :class:`ValueError` whose text the agent sees.
    """
    # Imported here: this module stays free of the database, as the command guard that uses its form is.
    from automation.script_items import require_scope
    from infra import saved_item_fills
    from infra.saved_fill_identity import FillApprovalError

    if raw is None or raw == []:
        return []
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        raise ValueError(_SHAPE)
    if len(raw) > MAX_SAVED_ITEMS:
        raise ValueError(_TOO_MANY)
    entries: dict[str, dict[str, Any]] = {}
    for name in dict.fromkeys(raw):
        try:
            item = saved_item_fills.usable_item(thread_id, name)
        except FillApprovalError as exc:
            raise ValueError(str(exc)) from None
        require_scope(thread_id, 'item', item.name, item.label)
        entries[item.name] = {"name": item.name, "label": item.label}
    return [entries[name] for name in sorted(entries)]
