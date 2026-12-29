"""The registrations that can hold the Files list's own rows, read without the rest of the registry."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import json
from pathlib import Path

from registry.entry_index import Location

EVERY_REGISTRATION = 'artifact_identities i JOIN artifact_registrations r ON r.artifact_id=i.id'

# CROSS JOIN fixes SQLite's order: the asked paths first, each found by idx_artifact_identities_keep_path.
_NEARBY = '''(SELECT i.id FROM json_each(?) asked CROSS JOIN artifact_identities i
              ON i.path=asked.value WHERE i.state='active' AND i.path IS NOT NULL
              UNION SELECT i.id FROM json_each(?) asked CROSS JOIN artifact_identities i
              ON i.path>=asked.value||'/' AND i.path<asked.value||'0' WHERE i.state='active' AND i.path IS NOT NULL
             ) nearby CROSS JOIN artifact_identities i ON i.id=nearby.id
             CROSS JOIN artifact_registrations r ON r.artifact_id=i.id'''


class NearbyRegistrations:
    """Narrows a registration read to paths at, under or above some entries. For a list, never for a removal.

    Paths are compared as stored. One that leads to an entry only through a link is found when a
    row of the list goes through that link too, and missed otherwise: the list may then show a kept
    entry as not kept. Whatever removes files reads every registration instead.

    ``rows`` gives each row's stored path and where it leads.
    """

    def __init__(self, rows: Mapping[str, Path]):
        self._stored = list(rows)
        self._written: dict[Path, set[Path]] = {}
        for stored, leads in rows.items():
            written = Path(stored)
            if written == leads:
                continue
            # What is left once the shared end is gone is the link, and what it stands for.
            while leads.name and leads.name == written.name:
                leads, written = leads.parent, written.parent
            self._written.setdefault(leads, set()).add(written)

    def source(self, locations: list[Location]) -> tuple[str, tuple[str, str]]:
        """The FROM clause that takes the place of ``EVERY_REGISTRATION``, and its values."""
        folders: set[Path] = set()
        for root, entry in locations:
            for folder in entry.parents:
                folders.add(folder)
                if folder == root:
                    break
        above = {spelled for folder in folders for spelled in self._spellings(folder)}
        entries = {spelled for _, entry in locations for spelled in self._spellings(entry)}
        return _NEARBY, (json.dumps(sorted({*self._stored, *entries, *above})), json.dumps(sorted(entries)))

    def _spellings(self, path: Path) -> Iterator[str]:
        """``path``, and how it is written through each link the rows go through."""
        yield str(path)
        for folder in (path, *path.parents) if self._written else ():
            for written in self._written.get(folder, ()):
                yield str(written / path.relative_to(folder))
