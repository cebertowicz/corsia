"""Removing one work-area entry: check it again, move it aside, record it, delete it.

In this order, so that a stop at any point leaves the file either listed or under
Deleted, never neither:

1. its work area is opened by handle, never through a link, and the entry walked;
2. the registry, as it stands now, must still allow the removal
   (``core.file_cleanup_registry``);
3. the entry moves into a holding folder beside it (``registry.holding``);
4. it is walked again, and must be exactly what was checked;
5. the Deleted record is written, in one transaction that first checks that the
   registry still says so;
6. the held bytes are deleted.

Before the record, any doubt puts the entry back. After it, the file has left, and
only the bytes remain to go. ``settle_held`` finishes what a stop cut short.

The remover keeps its holding folder locked while it works, so settling never
touches a removal in progress; a stopped process loses the lock. What cannot be
closed: a program that still has a file open keeps writing to it after the move,
and what it writes after the second walk goes with the file.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import errno
import fcntl
import os
from pathlib import Path
import sqlite3
import stat

from loguru import logger

from core.file_cleanup_judge import Entry, WorkFolder, in_repository, open_folder, work_folders
from core.file_cleanup_registry import Registry, Unchecked, read_stamp
from core.file_cleanup_state import INVENTORY, CleanupReport, failure_category
from core.thread_lifecycle_keep import KEPT, NOT_KEPT, UNKNOWN
from core.workspace_scaffolding import AtomicRenameUnavailableError, atomic_rename_noreplace_at
from infra.darwin_resource_policy import background_disk_io
from infra.database import TransactionOwnershipError, write_transaction
from registry.holding import has_holding_prefix, holding_instant, holding_name
from registry.keep_areas import WorkAreas
from registry.keep_removals import (
    TakenIdentities, expire_removals, identity_evidence, is_recorded, record_removal, retirement_candidates,
)
from registry.keep_walk import DIRECTORY_FLAGS, EntryFacts, item_signature, open_directory, walk_at, walked_facts

#: A rename the folder or its volume refuses.
_REFUSED = (OSError, AtomicRenameUnavailableError)


def _signatures(found: dict) -> dict:
    """What must not differ across the move, which itself changes only the top item's change time."""
    signatures = {parts: item_signature(info) for parts, info in found.items()}
    signatures[()] = signatures[()][:-1]
    return signatures


def remove_entry(db, registry: Registry, entry: Entry, now: datetime, report: CleanupReport) -> None:
    """Remove one entry that was due when judged; its outcome goes in ``report``.

    An entry already gone is no removal: nothing is recorded or reported.
    """
    with open_folder(entry.folder) as folder_fd:
        try:
            with background_disk_io():
                found = walk_at(folder_fd, entry.name)
        except OSError as error:
            if _is_there(folder_fd, entry.name):
                _log("could not be read", error)
                report.unread.append(entry.path)
            return
        facts = walked_facts(entry.name, found)
        # A link stays; this one took the entry's place since it was listed.
        verdict = KEPT if stat.S_ISLNK(found[()].st_mode) else _check(db, registry, entry, facts, now)
        if verdict != NOT_KEPT:
            (report.unread if verdict == UNKNOWN else report.kept).append(entry.path)
            return
        with _holding_folder(entry, folder_fd, report) as holding:
            if holding is None:
                return
            held_fd, at = holding
            held = entry.folder.path / holding_name(at)
            recorded: bool | None
            try:
                recorded = _unchanged(held_fd, entry.name, found) and _record(
                    db, registry, entry, folder_fd, held, at, stat.S_ISDIR(found[()].st_mode), facts, now, report)
            except Exception as error:
                recorded = _after_failure(db, entry, at, error, report)
            if recorded is None:
                report.held.append(held / entry.name)
            elif recorded:
                report.removed.append(entry.path)
                _delete(folder_fd, held_fd, entry.path, held, report)
            else:
                _put_back(folder_fd, held_fd, entry.path, held, report)


def _check(db, registry: Registry, entry: Entry, facts: EntryFacts, now: datetime) -> str:
    """``NOT_KEPT`` when the entry may leave now, ``UNKNOWN`` when that cannot be read, else ``KEPT``."""
    try:
        due, _ = registry.current().still_due(db, entry, facts, now)
        return NOT_KEPT if due else KEPT
    except Unchecked as error:
        _log("could not be checked", error)
        return UNKNOWN


def _unchanged(held_fd: int, name: str, found: dict) -> bool:
    """Whether the moved entry is exactly what was walked before the move."""
    try:
        with background_disk_io():
            return _signatures(walk_at(held_fd, name)) == _signatures(found)
    except OSError as error:
        raise Unchecked from error


@contextmanager
def _holding_folder(entry: Entry, folder_fd: int, report: CleanupReport) -> Iterator[tuple[int, datetime] | None]:
    """Move the entry into a new locked holding folder; give its handle and the removal's own instant.

    None when the entry did not move: it is where it was, or was already gone. The
    folder goes again once it is empty; settling removes one this could not.
    """
    at = datetime.now(timezone.utc)
    name = holding_name(at)
    held_fd = None
    try:
        try:
            os.mkdir(name, 0o700, dir_fd=folder_fd)
            held_fd = os.open(name, DIRECTORY_FLAGS, dir_fd=folder_fd)
            fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            atomic_rename_noreplace_at(folder_fd, entry.name, entry.name, destination_fd=held_fd)
        except _REFUSED as error:
            if _is_there(folder_fd, entry.name):
                _log("could not be moved aside", error)
                report.refused.append(entry.path)
            yield None
        else:
            yield held_fd, at
    finally:
        if held_fd is not None:
            os.close(held_fd)
        with suppress(OSError):
            os.rmdir(name, dir_fd=folder_fd)


def _became_repository(entry: Entry, folder_fd: int) -> bool:
    """Whether the entry, now moved aside, is part of a repository; making one changes no file already there."""
    try:
        return in_repository(entry.folder, folder_fd, [*os.listdir(folder_fd), entry.name])
    except OSError as error:
        raise Unchecked from error


def _record(db, registry: Registry, entry: Entry, folder_fd: int, held: Path, at: datetime, is_folder: bool,
            facts: EntryFacts, now: datetime, report: CleanupReport) -> bool:
    """Write the Deleted record unless something holds the entry now; say whether it was written.

    The registry is read before the write lock is taken. Under it the reading is only
    checked: one that is out of date gives the lock up and is made again. Each new
    reading follows a change someone else committed, so it waits on no one.
    """
    where = {entry.path: held}
    protected: set[str] = set()
    readings = 0
    while True:
        readings += 1
        report.record_passes = max(report.record_passes, readings)
        snapshot = registry.current(where)
        due, live = snapshot.still_due(db, entry, facts, now, where)
        if not due:
            return False
        taken = snapshot.taken(entry, held, is_folder=is_folder)
        evidence = retirement_candidates(db, taken)
        if _became_repository(entry, folder_fd):
            report.repository_held += 1
            return False
        with write_transaction(db, scope="file_cleanup_record") as connection:
            if not snapshot.live_inputs_match(connection, entry, live):
                report.kept.append(entry.path)
                return False
            current = identity_evidence(connection, evidence)
            protected.update(artifact_id for artifact_id, _, _ in taken
                             if artifact_id not in evidence or current.get(artifact_id) != evidence[artifact_id])
            if not snapshot.is_current(connection):
                continue
            identities = TakenIdentities(
                [artifact_id for artifact_id, _, _ in taken],
                [(artifact_id, str(entry.path) if exact else None) for artifact_id, _, exact in taken
                 if artifact_id not in protected],
            )
            record_removal(entry.path, owner_thread_id=entry.folder.owner, is_folder=is_folder,
                           db=connection, now=at, taken=identities)
            stamp = read_stamp(connection)
        # Set after commit. While the lock was held, only this removal changed the snapshot.
        snapshot.stamp = stamp
        return True


def _after_failure(db, entry: Entry, at: datetime, error: Exception, report: CleanupReport) -> bool | None:
    """Whether the record exists after a failed step; None when even that cannot be read.

    A commit can report a failure after it took hold, so only the record says
    whether the file has left. Unread, the entry stays held and settling asks again.
    """
    _log("could not be recorded", error)
    try:
        recorded = is_recorded(db, entry.path, at)
    except sqlite3.Error:
        return None
    if not recorded:
        (report.unread if isinstance(error, Unchecked) else report.refused).append(entry.path)
    return recorded


def _put_back(folder_fd: int, held_fd: int, path: Path, holding: Path, report: CleanupReport) -> None:
    """Return a held entry to its place, never over something made there since.

    One that can't return is still wanted, and stays held until its place is free.
    """
    name = path.name
    try:
        atomic_rename_noreplace_at(held_fd, name, name, destination_fd=folder_fd)
    except FileNotFoundError:
        return  # Something else removed it from the holding folder.
    except _REFUSED as error:
        _log("could not be put back", error)
        with suppress(ValueError):
            report.refused.remove(path)  # A failed record put it there; it is not where it was.
        report.held.append(holding / name)
        return
    report.put_back.append(path)


def _delete(folder_fd: int, held_fd: int, path: Path, holding: Path, report: CleanupReport) -> bool:
    """Delete a recorded entry's bytes; what the disk refuses stays in the holding folder."""
    try:
        with background_disk_io():
            remove_at(held_fd, path.name)
    except (OSError, RecursionError) as error:
        _log("could not be deleted", error)
        report.undeleted.append(holding / path.name if _is_there(folder_fd, path.name) else path)
        return False
    return True


def remove_at(dir_fd: int, name: str) -> None:
    """Remove ``name`` under ``dir_fd`` and everything in it, by handle; a link goes as a link."""
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(name, dir_fd=dir_fd)
            return
        fd = open_directory(name, dir_fd, info)
        try:
            for child in os.listdir(fd):
                remove_at(fd, child)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return  # Already gone.


def _is_there(folder_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _log(what: str, error: BaseException) -> None:
    logger.warning("file cleanup: an entry {}: {}", what, failure_category(error.__cause__ or error))


def settle_held(db, report: CleanupReport | None = None, *, now: datetime | None = None) -> CleanupReport:
    """Finish or undo every removal a stop cut short; needs nothing else of a run.

    An entry with its Deleted record is deleted; one without goes back to its
    place, to be judged again like any other. A removal in progress is passed over.
    What only looks like a holding folder is counted and not touched.
    """
    if db.in_transaction:
        raise TransactionOwnershipError("settling held entries requires a clean connection")
    report = report if report is not None else CleanupReport()
    areas = WorkAreas(db)
    if not areas.valid:
        report.stopped = INVENTORY  # The scopes read before the failure are still settled.
    for folder in work_folders(areas, report):
        try:
            with open_folder(folder) as folder_fd:
                for name in sorted(filter(has_holding_prefix, os.listdir(folder_fd))):
                    try:
                        _settle_one(db, folder, folder_fd, name, report)
                    except OSError as error:  # The others beside it are still settled.
                        _log("could not be settled", error)
                        report.unread.append(folder.path / name)
        except OSError as error:
            _log("could not be settled", error)
            report.unread.append(folder.path)
    expire_removals(db, now or datetime.now(timezone.utc))
    return report


def _settle_one(db, folder: WorkFolder, folder_fd: int, holding: str, report: CleanupReport) -> None:
    try:
        info = os.stat(holding, dir_fd=folder_fd, follow_symlinks=False)
    except FileNotFoundError:
        return  # Its removal finished meanwhile.
    at = holding_instant(holding)
    if at is None or not stat.S_ISDIR(info.st_mode):
        report.lookalikes.append(folder.path / holding)
        return
    held_fd = open_directory(holding, folder_fd, info)
    try:
        try:
            fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # Its removal is still working.
        # Another program can add to the folder, as Finder does. Each item has its own record or none.
        for name in sorted(os.listdir(held_fd)):
            _settle_entry(db, folder_fd, held_fd, folder.path / name, folder.path / holding, at, report)
    finally:
        os.close(held_fd)
    try:
        os.rmdir(holding, dir_fd=folder_fd)
    except OSError as error:
        if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
            raise


def _settle_entry(db, folder_fd: int, held_fd: int, path: Path, holding: Path, at: datetime,
                  report: CleanupReport) -> None:
    try:
        recorded = is_recorded(db, path, at)
    except sqlite3.Error as error:
        _log("could not be settled", error)
        report.held.append(holding / path.name)
        return
    if not recorded:
        _put_back(folder_fd, held_fd, path, holding, report)
    elif _delete(folder_fd, held_fd, path, holding, report):
        report.finished.append(path)
