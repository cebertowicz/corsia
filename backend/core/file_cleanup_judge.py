"""Which work-area entries the nightly file cleanup may remove, and when each one leaves.

The registry answers every question about Keep, ownership and repositories
(``registry.keep_areas``, ``registry.keep_state``). This module lists the disk and
puts its entries to those readers, in the entry's own spelling
(``registry.path_spelling``). It changes nothing.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import stat

from loguru import logger

from core.file_cleanup_state import CleanupReport, failure_category
from registry.entry_index import EntryIndex
from registry.holding import has_holding_prefix
from registry.keep_areas import AGENT_WORK_FOLDERS, PLATFORM_ENTRIES, PURGE_ONLY_ENTRIES, WorkAreas
from registry.keep_state import FirstWait, collect_marks, keep_state, leave_date
from registry.keep_walk import DIRECTORY_FLAGS, EntryFacts, _entry_time, entry_facts, is_repository_top
from registry.path_spelling import Respelling
from registry.script_holds import SCRIPT
from tools.host_path_resolution import containment_key

#: FK1 and FK4 under the same decision: the shortest way an entry can leave.
_UNKEPT_LIFE = timedelta(days=7)
_KEPT_LIFE = timedelta(days=90)
#: What is no entry of an agent's own folder here.
_PLATFORMS_OWN = PLATFORM_ENTRIES | PURGE_ONLY_ENTRIES


@dataclass(frozen=True)
class WorkFolder:
    """One work area: ``parts`` below a workspace or project folder ``scope``."""

    scope: Path
    parts: tuple[str, ...]
    owner: str | None  # the agent it belongs to; None for a shared working folder

    @property
    def path(self) -> Path:
        return self.scope.joinpath(*self.parts)


@dataclass(frozen=True)
class Entry:
    """One file or folder directly inside a work area."""

    folder: WorkFolder
    name: str
    own_time: float
    is_link: bool = False
    in_repository: bool = False  # what ``in_repository`` said of its work area

    @property
    def path(self) -> Path:
        return self.folder.path / self.name

    @property
    def location(self) -> tuple[Path, Path]:
        return self.folder.path, self.path


@contextmanager
def open_folder(folder: WorkFolder) -> Iterator[int]:
    """Open a work area by handle, each part below its scope without following a link.

    The scope folder itself is trusted and opened by path, but must be the real
    folder at that path, so what is opened is what ``folder.path`` names.
    """
    fd = os.open(folder.scope, DIRECTORY_FLAGS)
    try:
        if Path(os.path.realpath(folder.scope)) != folder.scope:
            raise OSError("a scope folder is reached through a link")
        for part in folder.parts:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def in_repository(folder: WorkFolder, fd: int, names: Collection[str]) -> bool:
    """Whether a work area, open as ``fd`` and holding ``names``, or its agent's own folder is the top of a repository.

    Its entries are then parts of that repository. Never looks higher: a workspace is itself a repository.
    """
    top = is_repository_top(names)
    if top or len(folder.parts) < 3:
        return top
    agents_own = os.open("..", DIRECTORY_FLAGS, dir_fd=fd)
    try:
        return is_repository_top(os.listdir(agents_own))
    finally:
        os.close(agents_own)


def _real_folder(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def work_folders(areas: WorkAreas, report: CleanupReport, wait: FirstWait | None = None) -> Iterator[WorkFolder]:
    """Every work area on the disk, whether or not its agent still has a row, or only those ``wait`` covers.

    A work area that is a link is not one: its target is no agent's folder. A
    folder that cannot be listed goes in ``unread``, and the others are still found.
    """
    for scope in dict.fromkeys(areas.scopes):
        shared = WorkFolder(scope, ("working",), None)
        threads = scope / ".threads"
        agents: list[str] = []
        try:
            if (wait is None or wait.covers(None)) and _real_folder(shared.path):
                yield shared
        except OSError as error:
            _unread(report, shared.path, error)
        try:
            if _real_folder(threads):
                agents = sorted(item.name for item in threads.iterdir()
                                if (wait is None or wait.covers(item.name)) and _real_folder(item))
        except OSError as error:
            _unread(report, threads, error)
        for agent in agents:
            yield WorkFolder(scope, (".threads", agent), agent)
            for name in AGENT_WORK_FOLDERS:
                inner = WorkFolder(scope, (".threads", agent, name), agent)
                try:
                    if _real_folder(inner.path):
                        yield inner
                except OSError as error:
                    _unread(report, inner.path, error)


def _unread(report: CleanupReport, path: Path, error: OSError) -> None:
    report.unread.append(path)
    logger.warning("file cleanup could not read a work area: {}", failure_category(error))


def _reserved(fd: int, name: str) -> bool:
    """Whether an item of an agent's own folder is one of the platform's, however it is spelled."""
    if name in _PLATFORMS_OWN:
        return True
    usual = containment_key(Path(name))
    if usual not in _PLATFORMS_OWN:
        return False
    try:
        first, second = (os.stat(item, dir_fd=fd, follow_symlinks=False) for item in (name, usual))
    except FileNotFoundError:
        return False
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def list_entries(areas: WorkAreas, report: CleanupReport, wait: FirstWait | None = None) -> list[Entry]:
    """Every entry in every work area, except the platform's own and holding folders."""
    entries: list[Entry] = []
    for folder in work_folders(areas, report, wait):
        agents_own = len(folder.parts) == 2
        found = []
        try:
            with open_folder(folder) as fd:
                names = os.listdir(fd)
                repository = in_repository(folder, fd, names)
                for name in names:
                    if has_holding_prefix(name) or (agents_own and _reserved(fd, name)):
                        continue
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # Gone since the listing.
                    found.append(Entry(folder, name, _entry_time(info), stat.S_ISLNK(info.st_mode), repository))
        except OSError as error:
            _unread(report, folder.path, error)
            continue
        entries.extend(found)
    return entries


def spelled_index(entries: Iterable[Entry], *, held: Mapping[Path, Path] | None = None) -> EntryIndex:
    """An index that finds these entries in any spelling; ``held`` as ``Respelling`` takes it."""
    return EntryIndex(Respelling((entry.path for entry in entries), held=held))


class Standing:
    """What the registry says about a batch of entries, read once.

    ``index`` is from ``spelled_index``; a caller that reads again for the same entries
    keeps it. Raises what the readers raise; ``areas.valid`` is False when an inventory
    read failed.
    """

    def __init__(self, db, areas: WorkAreas, entries: list[Entry], index: EntryIndex):
        self._db, self._areas = db, areas
        respell = index.respell
        keys = {str(entry.path): entry.path for entry in entries}
        allowed = areas.entries_for(list(keys), resolved=keys, index=index)
        repos = {respell(repo) for repo in areas.repos}
        # A project's own folder inside an entry is as little the cleanup's as a repository.
        inside = repos | {respell(scope) for scope in areas.scopes}
        holders = {folder for path in inside for folder in (path, *path.parents)}
        self._allowed = {
            entry.path for entry in entries
            if allowed.get(str(entry.path)) == entry.location
            and entry.path not in holders and not any(folder in repos for folder in entry.path.parents)
        }
        self._marks = collect_marks(
            db, [entry.location for entry in entries if entry.path in self._allowed],
            areas=areas, index=index)

    def allows(self, entry: Entry) -> bool:
        """Whether this is a work-area entry that no repository, project or person holds."""
        return entry.path in self._allowed

    def may_leave_by(self, entry: Entry, horizon: datetime) -> bool:
        """Whether an entry could leave by ``horizon``, from what is known without walking it.

        Its own time is never newer than its newest change, and a recorded keep only
        pushes its date later, so either alone can rule it out.
        """
        return self._out_of_time(entry, self._marks[entry.path], horizon)

    @staticmethod
    def _out_of_time(entry: Entry, marks: list[tuple[datetime | None, str]], horizon: datetime) -> bool:
        if datetime.fromtimestamp(entry.own_time, timezone.utc) + _UNKEPT_LIFE > horizon:
            return False
        return all(at is not None and at + _KEPT_LIFE <= horizon for at, _source in marks)

    def leaves(self, entry: Entry, facts: EntryFacts, now: datetime, wait: FirstWait,
               live: Iterable[tuple[datetime | None, str]] = ()) -> datetime:
        """The instant a walked entry leaves; ``allows`` must have said yes.

        ``live`` adds marks read since this standing was.
        """
        return self._leaves(entry, [*self._marks[entry.path], *live], facts, now, wait)

    def only_a_script_holds(self, entry: Entry, now: datetime, wait: FirstWait) -> bool:
        """Whether an entry ``may_leave_by`` ruled out would leave by ``now`` but for a registered script's folder.

        Walks the entry, and only when nothing recorded about it already says no.
        """
        others = [mark for mark in self._marks[entry.path] if mark[1] != SCRIPT]
        if len(others) == len(self._marks[entry.path]) or not self._out_of_time(entry, others, now):
            return False
        return self._leaves(entry, others, entry_facts(entry.path), now, wait) <= now

    def state(self, entry: Entry, facts: EntryFacts, now: datetime,
              marks: list[tuple[datetime | None, str]] | None = None) -> dict:
        """Return the Keep answer for an entry this standing allows."""
        return keep_state(str(entry.path), self._db, now, areas=self._areas, location=entry.location,
                          marks={entry.path: self._marks[entry.path] if marks is None else marks},
                          facts={entry.path: facts})

    def _leaves(self, entry: Entry, marks: list[tuple[datetime | None, str]], facts: EntryFacts,
                now: datetime, wait: FirstWait) -> datetime:
        return leave_date(self.state(entry, facts, now, marks), self._db, now, wait=wait)[0]
