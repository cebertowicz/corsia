"""Which cleanup entries a path touches: a Keep's, a registration's, a waiting draft's or a script's."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import os
from pathlib import Path

from infra.path_resolve import resolve_with_memo

Location = tuple[Path, Path]  # a work area's root, and an entry directly in it


class EntryIndex:
    """Finds the entries a path is at or under, and those it is a folder above in their work area.

    Two lookups per path, in place of a test against every entry. ``respell`` rewrites
    a path in an entry's own spelling (``registry.path_spelling``); without it, paths
    are compared as written.

    Answers are remembered by the path's text, so a caller that keeps the index and
    reads the registry again pays only for paths it has not met. What the disk said
    is remembered with them: which links a path went through, and how it is spelled.
    Each folder is followed once, so one more file in it costs one look at the disk.
    """

    def __init__(self, respell: Callable[[Path], Path] | None = None):
        self.respell = respell
        self.memo: dict[Path, Path] = {}
        self._locations: set[Location] = set()
        self._at: dict[Path, list[Location]] = {}
        self._below: dict[Path, list[Location]] = {}
        self._in_root: dict[Path, list[Location]] = {}
        self._roots_below: dict[Path, list[Path]] = {}
        self._known: dict[tuple[str | Path, bool, bool], tuple[Location, ...]] = {}
        self._places: set[str] = set()  # every entry, and every folder above one in its work area
        self._folders: dict[str, tuple[str, tuple[Location, ...]]] = {}  # where each leads, and the entries it is in

    def include(self, locations: Iterable[Location]) -> None:
        """Answer for these entries too; a new one makes every remembered answer incomplete."""
        for location in locations:
            if location in self._locations:
                continue
            self._known.clear()
            self._folders.clear()
            self._locations.add(location)
            root, entry = location
            self._at.setdefault(entry, []).append(location)
            self._places.add(str(entry))
            for ancestor in entry.parents:
                self._below.setdefault(ancestor, []).append(location)
                self._places.add(str(ancestor))
                if ancestor == root:
                    break
            if root not in self._in_root:
                for ancestor in root.parents:
                    self._roots_below.setdefault(ancestor, []).append(root)
            self._in_root.setdefault(root, []).append(location)

    def touched(self, path: str | Path, *, follow: bool, beyond: bool = False) -> tuple[Location, ...]:
        """The entries ``path`` touches; with ``follow``, by where it leads.

        A folder touches the entries below it in their own work area. With ``beyond`` it also
        touches those of every work area below it.
        """
        known = self._known.get((path, follow, beyond))
        if known is None and follow and not beyond and self.respell is None and isinstance(path, str):
            known = self._touched_by_folder(path)
            if known is not None:
                self._known[path, follow, beyond] = known
        if known is None:
            found: dict[Location, None] = {}
            for spelled in self._spellings(path, follow):
                for folder in (spelled, *spelled.parents):
                    found.update(dict.fromkeys(self._at.get(folder, ())))
                found.update(dict.fromkeys(self._below.get(spelled, ())))
                for root in self._roots_below.get(spelled, ()) if beyond else ():
                    found.update(dict.fromkeys(self._in_root[root]))
            known = self._known[path, follow, beyond] = tuple(found)
        return known

    def _touched_by_folder(self, path: str) -> tuple[Location, ...] | None:
        """The entries a file's folder is in, which are the file's too; None when the file needs its own lookup.

        That is a link, a place an entry is at or below, or a path whose last part names no file.
        """
        folder, _, name = path.rpartition('/')
        if not folder.startswith('/') or name in ('', '.', '..'):
            return None
        known = self._folders.get(folder)
        if known is None:
            leads = resolve_with_memo(folder, self.memo)
            inside = dict.fromkeys(location for place in (leads, *leads.parents) for location in self._at.get(place, ()))
            known = self._folders[folder] = (os.path.join(leads, ''), tuple(inside))
        leaf, plain = known[0] + name, Path(path)
        leads = self.memo.get(plain)
        if leads is None:
            if os.path.islink(leaf):
                return None
            leads = self.memo[plain] = Path(leaf)  # as the full lookup remembers it
        return known[1] if str(leads) == leaf and leaf not in self._places else None

    def _spellings(self, path: str | Path, follow: bool) -> list[Path]:
        leads = [resolve_with_memo(path, self.memo)] if follow else []
        if self.respell is None:
            return leads or [Path(path)]
        # As written too: a link that is itself the entry resolves away.
        return [self.respell(item) for item in (Path(path), *leads)]
