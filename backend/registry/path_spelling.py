"""Paths written in another spelling than the entry they name.

A volume can take names that differ in capitals, or in how an accent is composed,
for one file; another keeps them apart. The registry compares paths as text, so a
Keep on ``draft.md`` would not protect the entry listed as ``Draft.md``. A removal
asks here first: ``containment_key`` finds the paths that could be the same, and
the volume decides, by device and inode. When it cannot say, they are the same,
which only keeps more.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os
from pathlib import Path

from tools.host_path_resolution import containment_key


def _surely_different(first: Path, second: Path) -> bool:
    """Whether the volume says two paths name different files; a missing one names none."""
    try:
        a, b = os.lstat(first), os.lstat(second)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return True
    except OSError:
        return False
    return (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino)


class Respelling:
    """Rewrites a path in the spelling of the entry, or folder above one, that it names or is inside.

    ``held`` gives the folder an entry sits in now, for one a removal has moved from
    its own; its name is then compared there.
    """

    def __init__(self, entries: Iterable[Path], *, held: Mapping[Path, Path] | None = None):
        self.held = held or {}
        self._near: dict[str, list[Path]] = {}
        self._entries: dict[str, list[Path]] = {}
        for entry in dict.fromkeys(entries):
            self._entries.setdefault(containment_key(entry), []).append(entry)
        self._depths = sorted({len(entry.parts) for same in self._entries.values() for entry in same})
        self._written = {entry for same in self._entries.values() for entry in same}
        self._above = {containment_key(parent): parent for entry in self._written for parent in entry.parents}

    def __call__(self, path: Path) -> Path:
        """``path`` rewritten, or as given when it names no entry in another spelling."""
        keys = containment_key(path).split(os.sep)
        for depth in self._depths:
            if len(keys) < depth:
                break
            same = self._entries.get(os.sep.join(keys[:depth]))
            if same is None:
                continue
            top = Path(*path.parts[:depth])
            if top in self._written:
                return path
            for entry in same:
                if self._names(top, entry):
                    return entry.joinpath(*path.parts[depth:])
        above = self._above.get(os.sep.join(keys))
        if above is not None and above != path and not _surely_different(path, above):
            return above
        return path

    def could_name(self, path: str) -> list[Path]:
        """The entries ``path`` might name or be inside, by its text alone; the volume is not asked."""
        near = self._near.get(path)
        if near is None:
            keys = containment_key(Path(path)).split(os.sep)
            near = self._near[path] = [entry for depth in self._depths if depth <= len(keys)
                                       for entry in self._entries.get(os.sep.join(keys[:depth]), ())]
        return near

    def _names(self, top: Path, entry: Path) -> bool:
        if top.parent != entry.parent and _surely_different(top.parent, entry.parent):
            return False
        place = self.held.get(entry, entry.parent)
        return top.name == entry.name or not _surely_different(place / top.name, place / entry.name)
