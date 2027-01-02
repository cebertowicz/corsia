"""What the registry says about the entries due to leave, read once for many removals.

Reading it takes time in proportion to everything registered, and every other write
in the app waits while a removal holds the write lock. So the registry is read
outside the lock, for all due entries together, and each reading is stamped. Under
the lock a removal only compares the stamp: unchanged, the reading is still the
truth, and it serves the next entry too.

The stamp covers Keeps, registrations, identities and registered repositories.
Waiting drafts, registered scripts, project rows and whether the entry's agent is a
finished helper are compared under the lock after their file checks.
Git's lists of working copies are read for each entry before its record.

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
from typing import NamedTuple

from core.file_cleanup_judge import Entry, Standing, spelled_index
from core.thread_lifecycle_keep import NOT_KEPT, UNKNOWN, keep_verdicts
from registry.entry_index import EntryIndex
from registry.keep_areas import WorkAreas, project_scope_rows
from registry.keep_removals import active_identities, taken_with
from registry.keep_state import FirstWait, LiveHolds, collect_live_marks, first_wait, live_holds
from registry.keep_walk import EntryFacts
from registry.path_spelling import Respelling

#: What a registry read raises when it cannot answer.
_UNREADABLE = (sqlite3.Error, OSError, RuntimeError, ValueError)


class Unchecked(Exception):
    """A check before the record could not be made; its cause says why. Never "could not be removed"."""


class LiveInputs(NamedTuple):
    """What the stamp does not cover and one entry's date was worked out from."""

    holds: LiveHolds
    wait: FirstWait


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
                 due: Mapping[Entry, tuple], now: datetime, paths: Paths, warned: Mapping[Path, datetime]):
        self.stamp = stamp
        self._warned = warned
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
        """Whether Keeps, registrations and repository policy still say what was read."""
        try:
            return read_stamp(db) == self.stamp
        except _UNREADABLE as error:
            raise Unchecked from error

    def live_inputs_match(self, db, entry: Entry, live: LiveInputs) -> bool:
        """Check the database inputs to the most recent project, draft, script and first-wait checks."""
        try:
            return (project_scope_rows(db) == self.areas.project_rows
                    and LiveInputs(live_holds(db), first_wait(db, [entry.path])) == live)
        except _UNREADABLE as error:
            raise Unchecked from error

    def still_due(self, db, entry: Entry, facts: EntryFacts, now: datetime,
                  held: Mapping[Path, Path] | None = None) -> tuple[bool, LiveInputs | None]:
        """Whether the entry is due, with the live inputs used to check it.

        The shared Keep answer must be ``NOT_KEPT``. That also covers the platform's own
        entries and entries not yet due, so it is needed and never enough. The cleanup must
        still cover the entry's folder: its helper may have been started again since the
        listing. An entry an agent was warned about leaves only on the date the warning was for.
        """
        verdict = self._verdicts[entry.path]
        if verdict == UNKNOWN:
            raise Unchecked
        if verdict != NOT_KEPT or not self._standing.allows(entry):
            return False, None
        try:
            holds, wait = live = LiveInputs(live_holds(db), first_wait(db, [entry.path]))
            if not wait.covers(entry.folder.owner):
                return False, live
            marks = collect_live_marks(holds, [entry.location], areas=self.areas,
                                       index=spelled_index([entry], held=held))
            leaves = self._standing.leaves(entry, facts, now, wait, live=marks[entry.path])
            return leaves <= now and self._warned.get(entry.path, leaves) == leaves, live
        except _UNREADABLE as error:
            raise Unchecked from error

    def taken(self, entry: Entry, held: Path, *, is_folder: bool) -> list[tuple[str, str, bool]]:
        """The identities that leave with an entry moved into ``held``, for ``record_removal``."""
        return taken_with(entry.path, self._near.get(entry.path, ()), is_folder=is_folder, held=held)


class Registry:
    """The latest ``Snapshot`` for one run's due entries, each given with the facts it was walked with.

    ``warned`` has the date each entry's agent was warned of, for the entries that have an agent.
    """

    def __init__(self, db, due: Mapping[Entry, tuple], now: datetime, warned: Mapping[Path, datetime]):
        self._db, self._due, self._now, self._warned = db, due, now, warned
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
            if (latest is None or latest.stamp != stamp or latest.areas.project_rows != areas.project_rows
                    or (latest.areas.scopes, latest.areas.repos) != (areas.scopes, areas.repos)
                    or latest.areas.unlisted.keys() != areas.unlisted.keys()):
                self._latest = None
                self._paths.names.held = held or {}
                self._latest = latest = Snapshot(
                    self._db, stamp, areas, self._due, self._now, self._paths, self._warned)
            return latest
        except _UNREADABLE as error:
            raise Unchecked from error
