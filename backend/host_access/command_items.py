"""Saved items in a host-access command: the one form a command may use, and the lease's list of them.

A host-access command uses a saved item (a Settings › Keys entry) only as ``"$(corsia item NAME)"``: quoted,
as a program's argument, with nothing else inside the ``$( )``. NAME is the entry's short name
(``key_store.NAME_PATTERN``). The lease application lists each item a command may use (``saved_items``); the
person approves that list, and the command's own socket gives only the items both the command and the list name.
Nothing here reads a value.
"""

from __future__ import annotations

import re
from typing import Any

from infra.host_access_lease_types import MAX_SAVED_ITEMS
from infra.key_store_names import NAME_PATTERN

_NAME = NAME_PATTERN.pattern.removeprefix("^").removesuffix("$")
#: The substitution itself, as the command guard strips it before refusing any other ``$(``.
SUBSTITUTION_RE = re.compile(r"\$\(corsia item (" + _NAME + r")\)")
_QUOTED_RE = re.compile(r'"\$\(corsia item (' + _NAME + r')\)"')
_ANY_USE_RE = re.compile(r"corsia\s+item\b")

_SHAPE = "saved_items must be an array of Settings › Keys item names"
_TOO_MANY = f"saved_items lists at most {MAX_SAVED_ITEMS} items."
_NOT_HOST = ("Saved items reach only host-access commands. Ask for host access with {name} in saved_items, "
             "then run this command with host: true.")
_FOREGROUND = ("A command that uses a saved item runs only in the foreground, so CORSIA can hide the value in "
               "its output. Run it again without background or long_running.")
_FORM = ('Use a saved item only as "$(corsia item NAME)", quoted, as the program\'s argument, with nothing else '
         "inside the $( ). Other uses of corsia item are refused.")
_UNLISTED = ("This host access doesn't list the saved item {name}. Ask for host access that lists it in "
             "saved_items.")


def substitutions(command: str) -> tuple[str, ...]:
    """The item names the command uses in the exact quoted form, each once, in order."""
    return tuple(dict.fromkeys(_QUOTED_RE.findall(command)))


def stray_use(command: str) -> bool:
    """Whether the command runs ``corsia item`` anywhere other than the exact quoted form."""
    return _ANY_USE_RE.search(_QUOTED_RE.sub("", command)) is not None


def refusal_before_lease(command: str, *, host: bool, background: bool, long_running: bool) -> str | None:
    """Why a bash call can't use a saved item whatever its lease lists, or None.

    An ordinary (protected) shell never gets a value; a host command must use the exact form and run in the
    foreground, where its output is blanked before anything reads it.
    """
    names = substitutions(command)
    if not host:
        return _NOT_HOST.format(name=names[0]) if names else None
    if stray_use(command):
        return _FORM
    if names and (background or long_running):
        return _FOREGROUND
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
        entries[item.name] = {"name": item.name, "label": item.label}
    return [entries[name] for name in sorted(entries)]
