"""Which cleanup entries a path touches: a Keep's, a registration's or a waiting draft's file."""

from __future__ import annotations

from collections.abc import Callable, Iterable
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
    """

    def __init__(self, respell: Callable[[Path], Path] | None = None):
        self.respell = respell
        self.memo: dict[Path, Path] = {}
        self._locations: set[Location] = set()
        self._at: dict[Path, list[Location]] = {}
        self._below: dict[Path, list[Location]] = {}
        self._known: dict[tuple[str | Path, bool], tuple[Location, ...]] = {}

    def include(self, locations: Iterable[Location]) -> None:
        """Answer for these entries too; a new one makes every remembered answer incomplete."""
        for location in locations:
            if location in self._locations:
                continue
            self._known.clear()
            self._locations.add(location)
            root, entry = location
            self._at.setdefault(entry, []).append(location)
            for ancestor in entry.parents:
                self._below.setdefault(ancestor, []).append(location)
                if ancestor == root:
                    break

    def touched(self, path: str | Path, *, follow: bool) -> tuple[Location, ...]:
        """The entries ``path`` touches; with ``follow``, by where it leads."""
        known = self._known.get((path, follow))
        if known is None:
            found: dict[Location, None] = {}
            for spelled in self._spellings(path, follow):
                for folder in (spelled, *spelled.parents):
                    found.update(dict.fromkeys(self._at.get(folder, ())))
                found.update(dict.fromkeys(self._below.get(spelled, ())))
            known = self._known[path, follow] = tuple(found)
        return known

    def _spellings(self, path: str | Path, follow: bool) -> list[Path]:
        leads = [resolve_with_memo(path, self.memo)] if follow else []
        if self.respell is None:
            return leads or [Path(path)]
        # As written too: a link that is itself the entry resolves away.
        return [self.respell(item) for item in (Path(path), *leads)]
