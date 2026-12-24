"""What the registry says about the entries due to leave, read once for many removals.

Reading it takes time in proportion to everything registered, and every other write
in the app waits while a removal holds the write lock. So the registry is read
outside the lock, for all due entries together, and each reading is stamped. Under
the lock a removal only compares the stamp: unchanged, the reading is still the
truth, and it serves the next entry too.

The stamp covers Keeps, registrations, identities and registered repositories. It
does not cover waiting drafts and project folders, which are short lists and are
read again under the lock. Git's own lists of working copies are files, read again
for each entry before its record and never under the lock.

A removal that finds the registry changed reads it again with its entry already moved
aside, so a run remembers which entries each path touches and works out only the
paths it has not met. Not noticed, therefore: a link elsewhere repointed at a due
entry, or a name whose spelling changes, while the run is going. The entry itself is
walked again after the move.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
import sqlite3

from core.file_cleanup_judge import Entry, Standing, spelled_index
from core.thread_lifecycle_keep import NOT_KEPT, UNKNOWN, keep_verdicts
from registry.entry_index import EntryIndex
from registry.keep_areas import WorkAreas, scope_folders
from registry.keep_removals import active_identities, taken_with
from registry.keep_state import collect_draft_marks
from registry.path_spelling import Respelling

#: What a registry read raises when it cannot answer.
_UNREADABLE = (sqlite3.Error, OSError, RuntimeError, ValueError)


class Unchecked(Exception):
    """A check before the record could not be made; its cause says why. Never "could not be removed"."""


def read_stamp(db) -> tuple[int, int | None]:
    """Differs after any change to a Keep, a registration, an identity or a registered repository.

    The generation does not count a new identity that nothing has registered yet, so
    the newest identity's row is read with it.
    """
    return tuple(db.execute(
        "SELECT value, (SELECT MAX(rowid) FROM artifact_identities) FROM file_keep_generation WHERE singleton=1"
    ).fetchone())


class Paths:
    """What a run has worked out about paths, for every reading of the registry it makes."""

    def __init__(self, due: Mapping[Entry, tuple]):
        self.spelled = spelled_index(due)  # for the cleanup's own answer
        self.names: Respelling = self.spelled.respell
        self.written = EntryIndex()  # for the shared Keep answer


class Snapshot:
    """One reading for every due entry."""

    def __init__(self, db, stamp: tuple[int, int | None], areas: WorkAreas,
                 due: Mapping[Entry, tuple], now: datetime, paths: Paths):
        self.stamp = stamp
        self.areas = areas
        self._standing = Standing(db, areas, list(due), paths.spelled)
        if not areas.valid:
            raise OSError("the work-area inventory could not be read")
        facts = {entry.path: walked for entry, walked in due.items()}
        self._verdicts = keep_verdicts(db, areas.workspace, now, list(facts), facts=facts, index=paths.written)
        if set(self._verdicts.values()) == {UNKNOWN}:  # Not one entry's trouble: never kept for the next one.
            raise OSError("the Keep reader could not answer")
        self._near: dict[Path, list[tuple[str, str]]] = {}
        for identity in active_identities(db):
            for path in paths.names.could_name(identity[1]):
                self._near.setdefault(path, []).append(identity)

    def is_current(self, db) -> bool:
        """Whether the registry still says what was read; under the write lock, it goes on saying it."""
        try:
            return (read_stamp(db) == self.stamp
                    and list(scope_folders(db, self.areas.workspace)) == self.areas.scopes)
        except _UNREADABLE as error:
            raise Unchecked from error

    def still_due(self, db, entry: Entry, facts: tuple, now: datetime, rollout: str,
                  held: Mapping[Path, Path] | None = None) -> bool:
        """Whether nothing holds the entry and its date has come, by ``facts`` walked since.

        The shared Keep answer must be ``NOT_KEPT``. That also covers the platform's own
        entries and entries not yet due, so it is needed and never enough.
        """
        verdict = self._verdicts[entry.path]
        if verdict == UNKNOWN:
            raise Unchecked
        if verdict != NOT_KEPT or not self._standing.allows(entry):
            return False
        try:
            drafts = collect_draft_marks(db, [entry.location], areas=self.areas,
                                         index=spelled_index([entry], held=held))
            return not drafts[entry.path] and self._standing.leaves(entry, facts, now, rollout) <= now
        except _UNREADABLE as error:
            raise Unchecked from error

    def taken(self, entry: Entry, held: Path, *, is_folder: bool) -> list[tuple[str, str, bool]]:
        """The identities that leave with an entry moved into ``held``, for ``record_removal``."""
        return taken_with(entry.path, self._near.get(entry.path, ()), is_folder=is_folder, held=held)


class Registry:
    """The latest ``Snapshot`` for one run's due entries, each given with the facts it was walked with."""

    def __init__(self, db, due: Mapping[Entry, tuple], now: datetime):
        self._db, self._due, self._now = db, due, now
        self._latest: Snapshot | None = None
        self._paths = Paths(due)

    def current(self, held: Mapping[Path, Path] | None = None) -> Snapshot:
        """The latest snapshot, or a new one when anything it was read from has changed.

        ``held`` gives the holding folder of an entry already moved.

        The stamp is read first, so a change made while the rest is read leaves the
        snapshot out of date and never passes for part of it.
        """
        try:
            stamp, areas = read_stamp(self._db), WorkAreas(self._db)
            if not areas.valid:
                raise OSError("the work-area inventory could not be read")
            latest = self._latest
            if (latest is None or latest.stamp != stamp
                    or (latest.areas.scopes, latest.areas.repos) != (areas.scopes, areas.repos)):
                self._latest = None
                self._paths.names.held = held or {}
                self._latest = latest = Snapshot(self._db, stamp, areas, self._due, self._now, self._paths)
            return latest
        except _UNREADABLE as error:
            raise Unchecked from error
