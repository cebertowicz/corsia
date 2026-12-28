"""Where a checkout's Git directory is, read from its files as Git reads them, without running Git."""

from __future__ import annotations

import os
from pathlib import Path

_GITDIR_PREFIX = "gitdir: "


def read_pointer(pointer: Path) -> str | None:
    """Return a Git pointer file's content, or None when it cannot be read."""
    try:
        return pointer.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def pointer_target(pointer: Path, raw: str) -> Path | None:
    """Resolve one Git pointer path, relative to the folder holding the pointer file.

    The ``.git`` file of a linked checkout writes ``gitdir: <path>`` (the caller takes
    off that exact prefix, as Git requires it); ``commondir`` writes the path alone.
    Git drops only trailing line endings and reads the rest literally — spaces kept,
    no ``~`` expansion — so this does too, or a caller could read a different folder
    from the one Git then uses.
    """
    target = raw.rstrip("\r\n")
    if not target or "\n" in target or "\0" in target:
        return None
    # An absolute target replaces the folder. ``Path.resolve`` raises on a link loop before Python 3.13.
    return Path(os.path.realpath(pointer.parent / target))


def git_directory(repo: Path) -> Path | None:
    """Return the Git directory ``repo``'s ``.git`` is or points to; None when it names none.

    ``.git`` is a file in a linked worktree and in a submodule. The directory a
    pointer names may not exist.
    """
    marker = repo / ".git"
    if marker.is_dir():
        return marker.resolve(strict=False)
    raw = read_pointer(marker) if marker.is_file() else None
    if raw is None or not raw.startswith(_GITDIR_PREFIX):
        return None
    return pointer_target(marker, raw[len(_GITDIR_PREFIX):])
