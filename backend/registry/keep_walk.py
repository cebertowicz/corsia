"""Filesystem facts for one cleanup entry, without following symlinks."""

from __future__ import annotations

import os
import stat
from pathlib import Path

_MARKER = ".corsia-keep"


def _raise(error: OSError) -> None:
    raise error


def _entry_time(entry: os.stat_result) -> float:
    times = [entry.st_mtime, entry.st_ctime]
    birth = getattr(entry, "st_birthtime", None)
    if birth is not None:
        times.append(birth)
    return max(times)


def entry_facts(entry: Path) -> tuple[float, float | None]:
    """Return newest addition/change and the newest keep marker's time.

    An I/O error propagates; a failed walk cannot establish that an entry is safe
    to remove. Directory symlinks are measured as links and never traversed.
    """
    info = entry.lstat()
    newest = _entry_time(info)
    marker = newest if entry.name == _MARKER else None
    if stat.S_ISDIR(info.st_mode):
        for root, directories, files in os.walk(entry, followlinks=False, onerror=_raise):
            for name in (*directories, *files):
                changed = _entry_time(os.lstat(os.path.join(root, name)))
                newest = max(newest, changed)
                if name == _MARKER and name in files:
                    marker = max(marker or changed, changed)
    return newest, marker


def entry_estimate(entry: Path) -> tuple[float, float | None]:
    """Return the entry's own times and its top keep marker, without walking it.

    The Files list shows a date per row and never lists a folder's contents, so it
    reads at most two inodes here. A change deeper in a folder is not seen, which
    can only make a shown date earlier; removal walks the entry live before acting.
    """
    info = entry.lstat()
    newest = _entry_time(info)
    marker = newest if entry.name == _MARKER else None
    if stat.S_ISDIR(info.st_mode):
        try:
            found = (entry / _MARKER).lstat()
        except FileNotFoundError:
            return newest, marker
        if not stat.S_ISDIR(found.st_mode):
            marker = _entry_time(found)
            newest = max(newest, marker)
    return newest, marker


def folder_may_hide_marker(entry: Path) -> bool:
    """Whether the entry is a folder, which may hold a nested marker the estimate cannot see.

    An entry is the top-level item holding the row's file; when it is a folder, a
    marker inside it can't be ruled out without the walk.
    """
    return stat.S_ISDIR(entry.lstat().st_mode)
