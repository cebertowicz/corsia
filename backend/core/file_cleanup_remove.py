"""Removing one work-area entry: check it again, move it aside, record it, delete it.

In this order, so that a stop at any point leaves the file either listed or under
Deleted, never neither:

1. its work area is opened by handle, never through a link, and the entry walked;
2. the registry is read fresh, and must still allow the removal;
3. the entry moves into a holding folder beside it (``registry.holding``);
4. it is walked again, and must be exactly what was checked;
5. the Deleted record is written, in one transaction that reads Keep once more;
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

from core.file_cleanup_judge import Entry, Standing, WorkFolder, open_folder, work_folders
from core.file_cleanup_state import INVENTORY, CleanupReport, failure_category
from core.thread_lifecycle_keep import KEPT, NOT_KEPT, UNKNOWN, keep_verdicts
from core.workspace_scaffolding import AtomicRenameUnavailableError, atomic_rename_noreplace_at
from infra.database import TransactionOwnershipError, write_transaction
from registry.holding import has_holding_prefix, holding_instant, holding_name
from registry.keep_areas import WorkAreas
from registry.keep_removals import is_recorded, record_removal
from registry.keep_walk import DIRECTORY_FLAGS, item_signature, open_directory, walk_at, walked_facts

#: A rename the folder or its volume refuses.
_REFUSED = (OSError, AtomicRenameUnavailableError)


class _Unchecked(Exception):
    """A check before the record could not be made; its cause says why. Never "could not be removed"."""


def _generation(db) -> int:
    """Raised by every change to a Keep, a registration or a registered repository."""
    return db.execute("SELECT value FROM file_keep_generation WHERE singleton=1").fetchone()[0]


def _signatures(found: dict) -> dict:
    """What must not differ across the move, which itself changes only the top item's change time."""
    signatures = {parts: item_signature(info) for parts, info in found.items()}
    signatures[()] = signatures[()][:-1]
    return signatures


def remove_entry(db, entry: Entry, now: datetime, rollout: str, report: CleanupReport) -> None:
    """Remove one entry that was due when judged; its outcome goes in ``report``.

    An entry already gone is no removal: nothing is recorded or reported.
    """
    with open_folder(entry.folder) as folder_fd:
        try:
            found = walk_at(folder_fd, entry.name)
        except OSError as error:
            if _is_there(folder_fd, entry.name):
                _log("could not be read", error)
                report.unread.append(entry.path)
            return
        facts = walked_facts(entry.name, found)
        generation = _generation(db)
        areas = WorkAreas(db)
        verdict = _check(db, areas, entry, facts, now, rollout)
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
                # On the disk before the record is, so a power cut cannot leave a record of a move that never was.
                os.fsync(held_fd)
                os.fsync(folder_fd)
                recorded = _unchanged(held_fd, entry.name, found) and _record(
                    db, entry, held, at, stat.S_ISDIR(found[()].st_mode), facts, now, rollout, areas, generation)
            except Exception as error:
                recorded = _after_failure(db, entry, at, error, report)
            if recorded is None:
                report.held.append(entry.path)
            elif recorded:
                report.removed.append(entry.path)
                _delete(held_fd, entry.name, entry.path, report)
            else:
                _put_back(folder_fd, held_fd, entry.name, entry.path, report)


def _check(db, areas: WorkAreas, entry: Entry, facts: tuple, now: datetime, rollout: str) -> str:
    """The shared Keep answer, given only for an entry this cleanup finds due itself.

    ``NOT_KEPT`` also covers the platform's own entries and entries not yet due, so
    the work-area check and the leave date come first.
    """
    try:
        if not _still_due(db, areas, entry, facts, now, rollout):
            return KEPT
    except _Unchecked as error:
        _log("could not be checked", error)
        return UNKNOWN
    return keep_verdicts(db, areas.workspace, now, [entry.path], facts={entry.path: facts})[entry.path]


def _still_due(db, areas: WorkAreas, entry: Entry, facts: tuple, now: datetime, rollout: str,
               held: Path | None = None) -> bool:
    """Whether nothing holds the entry and its date has come, read now; ``_Unchecked`` when unreadable."""
    try:
        standing = Standing(db, areas, [entry], held=held)
        if not areas.valid:
            raise OSError("the work-area inventory could not be read")
        return standing.allows(entry) and standing.leaves(entry, facts, now, rollout) <= now
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as error:
        raise _Unchecked from error


def _unchanged(held_fd: int, name: str, found: dict) -> bool:
    """Whether the moved entry is exactly what was walked before the move."""
    try:
        return _signatures(walk_at(held_fd, name)) == _signatures(found)
    except OSError as error:
        raise _Unchecked from error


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


def _record(db, entry: Entry, held: Path, at: datetime, is_folder: bool, facts: tuple, now: datetime,
            rollout: str, areas: WorkAreas, generation: int) -> bool:
    """Write the Deleted record unless something holds the entry now; say whether it was written."""
    with write_transaction(db, scope="file_cleanup_record") as connection:
        if _generation(connection) != generation:
            areas = WorkAreas(connection)  # A repository may have been registered since.
        if not _still_due(connection, areas, entry, facts, now, rollout, held):
            return False
        record_removal(entry.path, owner_thread_id=entry.folder.owner, is_folder=is_folder,
                       db=connection, now=at, held=held)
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
        (report.unread if isinstance(error, _Unchecked) else report.refused).append(entry.path)
    return recorded


def _put_back(folder_fd: int, held_fd: int, name: str, path: Path, report: CleanupReport) -> None:
    """Return a held entry to its place, never over something made there since."""
    try:
        atomic_rename_noreplace_at(held_fd, name, name, destination_fd=folder_fd)
    except FileNotFoundError:
        return  # Something else removed it from the holding folder.
    except _REFUSED as error:
        _log("could not be put back", error)
        report.held.append(path)
        return
    report.put_back.append(path)


def _delete(held_fd: int, name: str, path: Path, report: CleanupReport) -> bool:
    """Delete a recorded entry's bytes; what the disk refuses stays held."""
    try:
        remove_at(held_fd, name)
    except (OSError, RecursionError) as error:
        _log("could not be deleted", error)
        report.held.append(path)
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


def settle_held(db, report: CleanupReport | None = None) -> CleanupReport:
    """Finish or undo every removal a stop cut short; needs nothing else of a run.

    An entry with its Deleted record is deleted; one without goes back to its
    place, to be judged again like any other. A removal in progress is passed over.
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
    return report


def _settle_one(db, folder: WorkFolder, folder_fd: int, holding: str, report: CleanupReport) -> None:
    try:
        info = os.stat(holding, dir_fd=folder_fd, follow_symlinks=False)
    except FileNotFoundError:
        return  # Its removal finished meanwhile.
    at = holding_instant(holding)
    if at is None or not stat.S_ISDIR(info.st_mode):
        report.left_alone.append(folder.path / holding)
        return
    held_fd = open_directory(holding, folder_fd, info)
    try:
        try:
            fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # Its removal is still working.
        names = os.listdir(held_fd)
        if len(names) > 1:
            report.left_alone.append(folder.path / holding)
            return
        for name in names:
            _settle_entry(db, folder, folder_fd, held_fd, name, at, report)
    finally:
        os.close(held_fd)
    try:
        os.rmdir(holding, dir_fd=folder_fd)
    except OSError as error:
        if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
            raise


def _settle_entry(db, folder: WorkFolder, folder_fd: int, held_fd: int, name: str, at: datetime,
                  report: CleanupReport) -> None:
    path = folder.path / name
    try:
        recorded = is_recorded(db, path, at)
    except sqlite3.Error as error:
        _log("could not be settled", error)
        report.held.append(path)
        return
    if not recorded:
        _put_back(folder_fd, held_fd, name, path, report)
    elif _delete(held_fd, name, path, report):
        report.finished.append(path)
