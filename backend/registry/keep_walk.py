"""Filesystem facts for one cleanup entry, without following symlinks."""

from __future__ import annotations

import errno
import os
import stat
from collections import defaultdict
from collections.abc import Collection, Iterable, Set
from pathlib import Path
from typing import NamedTuple

_MARKER = ".corsia-keep"
_REPOSITORY = ".git"
#: What a repository's own folder holds; a bare clone is only that folder, under any name.
_REPOSITORY_ITEMS = frozenset({"HEAD", "objects", "refs"})
#: The file that marks a package cache: what is below its folder can be downloaded again.
_CACHE_TAG = "CACHEDIR.TAG"
#: What a Python environment's folder holds. Some tools tag that folder too, and it can hold a clone someone works in.
_ENVIRONMENT = "pyvenv.cfg"


def _raise(error: OSError) -> None:
    raise error


class EntryFacts(NamedTuple):
    """What one entry's items say about when it leaves."""

    newest: float  # the newest addition or change anywhere in it
    marker: float | None  # its newest keep marker's time
    repository: bool | None = None  # whether it holds a Git repository outside any package cache; None when not walked
    linked_copy: bool | None = None  # whether it holds a linked working copy, anywhere; None when not walked


def _is_marker(name: str) -> bool:
    """Whether an item's name makes it a keep marker, in any capitals.

    A volume that ignores case takes ``.CORSIA-KEEP`` for the marker, and on another it only keeps more.
    """
    return name.casefold() == _MARKER


def _marks_linked_copy(name: str, info: os.stat_result) -> bool:
    """Whether an item is the ``.git`` file Git puts at the top of a linked working copy.

    A full clone has a folder there. Git's file names the repository, so an empty one, which some
    package caches carry, is not Git's. A link counts, wherever it leads.
    """
    if name.casefold() != _REPOSITORY or stat.S_ISDIR(info.st_mode):
        return False
    return not (stat.S_ISREG(info.st_mode) and info.st_size == 0)


def in_linked_copy(path: Path, seen: dict[Path, bool]) -> bool:
    """Whether a folder above ``path`` is the top of a linked working copy; ``seen`` remembers each folder's answer."""
    for folder in path.parents:
        if folder not in seen:
            try:
                seen[folder] = _marks_linked_copy(_REPOSITORY, (folder / _REPOSITORY).lstat())
            except (FileNotFoundError, NotADirectoryError):
                seen[folder] = False
        if seen[folder]:
            return True
    return False


def _entry_time(entry: os.stat_result) -> float:
    times = [entry.st_mtime, entry.st_ctime]
    birth = getattr(entry, "st_birthtime", None)
    if birth is not None:
        times.append(birth)
    return max(times)


#: Opens one directory by handle, never through a link at that name.
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def item_signature(info: os.stat_result) -> tuple:
    """What identifies one walked item exactly: its kind, inode, size and change times."""
    return (stat.S_IFMT(info.st_mode), info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def open_directory(name: str, dir_fd: int, expected: os.stat_result) -> int:
    """Open ``name`` under ``dir_fd`` as the very directory ``expected`` describes.

    Raises ``OSError`` for a link, a non-directory or a different directory, and
    ``EXDEV`` for another volume mounted there: its files are not the entry's.
    """
    fd = os.open(name, DIRECTORY_FLAGS, dir_fd=dir_fd)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            raise OSError("a folder changed while it was opened")
        if opened.st_dev != os.fstat(dir_fd).st_dev:
            raise OSError(errno.EXDEV, "another volume is mounted here")
    except OSError:
        os.close(fd)
        raise
    return fd


def walk_at(dir_fd: int, name: str) -> dict[tuple[str, ...], os.stat_result]:
    """Every item of entry ``name`` in the directory open as ``dir_fd``, by its parts below the entry.

    The entry itself is under ``()``. Walks by handle, never through a link or into
    another volume, with handles open only along the current path. An I/O error propagates.
    """
    found: dict[tuple[str, ...], os.stat_result] = {(): os.stat(name, dir_fd=dir_fd, follow_symlinks=False)}

    def walk(parent_fd: int, item: str, parts: tuple[str, ...]) -> None:
        if not stat.S_ISDIR(found[parts].st_mode):
            return
        fd = open_directory(item, parent_fd, found[parts])
        try:
            for child in os.listdir(fd):
                found[(*parts, child)] = os.stat(child, dir_fd=fd, follow_symlinks=False)
                walk(fd, child, (*parts, child))
        finally:
            os.close(fd)

    try:
        walk(dir_fd, name, ())
    except RecursionError as error:
        raise OSError("an entry is too deep to walk") from error
    return found


def is_repository_top(names: Collection[str]) -> bool:
    """Whether a folder that holds items of these names is the top of a Git repository, a bare one included."""
    return _REPOSITORY_ITEMS.issubset(names) or any(name.casefold() == _REPOSITORY for name in names)


def _repository_outside_caches(repositories: Iterable[tuple[str, ...]], caches: Set[tuple[str, ...]]) -> bool:
    """Whether a folder in ``repositories`` has no folder of ``caches`` above it; both are parts below the entry.

    A tag in the repository's own folder says nothing about it. Only names are read, and nothing in a
    repository is run or opened: its own configuration can name programs to run.
    """
    return any(all(place[:depth] not in caches for depth in range(len(place))) for place in repositories)


def walked_facts(name: str, found: dict[tuple[str, ...], os.stat_result]) -> EntryFacts:
    """``entry_facts`` read from ``walk_at``'s answer for entry ``name``."""
    times = {parts: _entry_time(info) for parts, info in found.items()}
    markers = [times[parts] for parts, info in found.items()
               if _is_marker(parts[-1] if parts else name)
               and (not parts or not stat.S_ISDIR(info.st_mode))]
    inside: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for parts in filter(None, found):
        inside[parts[:-1]].append(parts[-1])
    repositories = [folder for folder, names in inside.items() if is_repository_top(names)]
    if is_repository_top([name]):
        repositories.append(())
    caches = {parts[:-1] for parts, info in found.items()
              if parts and parts[-1] == _CACHE_TAG and stat.S_ISREG(info.st_mode)
              and (*parts[:-1], _ENVIRONMENT) not in found}
    linked = any(_marks_linked_copy(parts[-1] if parts else name, info) for parts, info in found.items())
    return EntryFacts(max(times.values()), max(markers, default=None),
                      _repository_outside_caches(repositories, caches), linked)


def entry_facts(entry: Path) -> EntryFacts:
    """Return newest addition/change, the newest keep marker's time and whether it holds a Git repository.

    An I/O error propagates; a failed walk cannot establish that an entry is safe
    to remove. Directory symlinks are measured as links and never traversed.
    """
    info = entry.lstat()
    newest = _entry_time(info)
    marker = newest if _is_marker(entry.name) else None
    repositories: list[tuple[str, ...]] = [()] if is_repository_top([entry.name]) else []
    caches: set[tuple[str, ...]] = set()
    linked = _marks_linked_copy(entry.name, info)
    if stat.S_ISDIR(info.st_mode):
        for root, directories, files in os.walk(entry, followlinks=False, onerror=_raise):
            if is_repository_top((*directories, *files)):
                repositories.append(Path(root).relative_to(entry).parts)
            for name in (*directories, *files):
                item = os.lstat(os.path.join(root, name))
                changed = _entry_time(item)
                newest = max(newest, changed)
                if _is_marker(name) and not stat.S_ISDIR(item.st_mode):
                    marker = max(marker or changed, changed)
                linked = linked or _marks_linked_copy(name, item)
                if name == _CACHE_TAG and stat.S_ISREG(item.st_mode) and _ENVIRONMENT not in (*directories, *files):
                    caches.add(Path(root).relative_to(entry).parts)
    return EntryFacts(newest, marker, _repository_outside_caches(repositories, caches), linked)


def entry_estimate(entry: Path) -> EntryFacts:
    """Return the entry's own times and its top keep marker, without walking it.

    The Files list shows a date per row and never lists a folder's contents, so it
    reads at most two inodes here. A change deeper in a folder is not seen, which
    can only make a shown date earlier; removal walks the entry live before acting.
    """
    info = entry.lstat()
    newest = _entry_time(info)
    marker = newest if _is_marker(entry.name) else None
    if stat.S_ISDIR(info.st_mode):
        try:
            found = (entry / _MARKER).lstat()
        except FileNotFoundError:
            return EntryFacts(newest, marker)
        if not stat.S_ISDIR(found.st_mode):
            marker = _entry_time(found)
            newest = max(newest, marker)
    return EntryFacts(newest, marker)


def folder_may_hide_marker(entry: Path) -> bool:
    """Whether the entry is a folder, which may hold a nested marker the estimate cannot see.

    An entry is the top-level item holding the row's file; when it is a folder, a
    marker inside it can't be ruled out without the walk.
    """
    return stat.S_ISDIR(entry.lstat().st_mode)
