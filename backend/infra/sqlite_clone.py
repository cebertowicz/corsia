"""Copy-on-write snapshot of a SQLite database file whose write lock the caller holds.

The pre-migration backup used to copy every page through SQLite's backup API: about 0.5 GB/s, so close to a
minute on a 25 GB database, all of it inside the migration's write hold while the app cannot start. On a
file system that clones (APFS on macOS; btrfs or XFS on Linux) the same snapshot is a metadata operation
that takes milliseconds and shares blocks with the live database until either side changes a page.

Why a clone is a consistent snapshot here: the caller holds the database's write lock (``BEGIN IMMEDIATE``)
and has written nothing yet. No other connection can commit, so the WAL can only grow by nothing, and only a
writer can reset it, so it cannot be reset either. A concurrent passive checkpoint may copy WAL pages into
the main file between the two clones, but the cloned WAL still holds those frames and replays the same
pages over them. The pair is therefore exactly what SQLite recovers after a power cut at that instant,
which it is built to recover. The clone is then opened once to fold its WAL in, so the backup is one
self-contained file like the backup API's.

Anything that is not a clone-capable file system raises ``CloneUnsupported`` before a target file exists,
and the caller falls back to the backup API.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import sqlite3
import struct
import sys
import tempfile
import threading
from pathlib import Path

from infra import startup_progress
from infra.db_hold_spans import span
from infra.fs_durability import fsync_file

log = logging.getLogger(__name__)

#: Linux ``FICLONE`` ioctl request number (``_IOW(0x94, 9, int)``).
_FICLONE = 0x40049409

#: errno values that mean "this file system or platform cannot clone", never a real failure.
_UNSUPPORTED = {
    errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL, errno.ENOSYS, errno.ENOTTY, errno.EPERM,
}


class CloneUnsupported(Exception):
    """The platform or file system cannot clone; no target file was left behind."""


class CloneInconsistent(RuntimeError):
    """The clone does not hold the locked state, so the write-lock reasoning above failed."""


def _clone_file(source: Path, target: Path) -> None:
    """Clone one file to a new path, owner-only. Raises ``CloneUnsupported`` or ``OSError``."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        clonefile = getattr(libc, "clonefile", None)
        if clonefile is None:
            raise CloneUnsupported("clonefile is not available")
        if clonefile(os.fsencode(source), os.fsencode(target), 0) != 0:
            code = ctypes.get_errno()
            if code in _UNSUPPORTED:
                raise CloneUnsupported(os.strerror(code))
            raise OSError(code, os.strerror(code), str(target))
        # clonefile copies the live file's mode, so until this narrows it the clone is readable by
        # exactly whoever can already read the live database beside it, and no one else.
        try:
            os.chmod(target, 0o600)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return
    if not sys.platform.startswith("linux"):
        raise CloneUnsupported(f"no clone on {sys.platform}")
    import fcntl

    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(source, "rb") as reader:
            fcntl.ioctl(descriptor, _FICLONE, reader.fileno())
    except OSError as error:
        os.close(descriptor)
        target.unlink(missing_ok=True)
        if error.errno in _UNSUPPORTED:
            raise CloneUnsupported(os.strerror(error.errno)) from error
        raise
    os.close(descriptor)


def _folder_clones(source: Path) -> bool | None:
    """Whether ``source``'s folder can clone, found by cloning a one-byte file there and removing it.

    None when the check itself failed, with the cause logged: the folder may well clone.
    """
    try:
        with tempfile.TemporaryDirectory(prefix=f".{source.name}.clone-check-", dir=source.parent) as folder:
            original = Path(folder, "original")
            original.write_bytes(b"x")
            _clone_file(original, Path(folder, "clone"))
    except CloneUnsupported:
        return False
    except OSError:
        log.warning("Could not check whether %s can clone", source.parent, exc_info=True)
        return None
    return True


def can_clone_beside(source: Path) -> bool:
    """Whether ``source``'s folder is known to clone. A check that failed answers no."""
    return _folder_clones(source) is True


def _darwin_private_size(path: Path) -> int | None:
    """The private size macOS reports for ``path``, or None when it cannot be read.

    A volume that does not report private sizes is an ordinary None; any other failure is logged.
    Layout from ``sys/attr.h``: ``ATTR_BIT_MAP_COUNT`` (5), ``ATTR_CMNEXT_PRIVATESIZE`` (0x8) in
    forkattr, requested with ``FSOPT_ATTR_CMN_EXTENDED`` (0x20).
    """
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        getattrlist = libc.getattrlist

        class AttrList(ctypes.Structure):
            _fields_ = [("bitmapcount", ctypes.c_uint16), ("reserved", ctypes.c_uint16)] + [
                (name, ctypes.c_uint32) for name in ("commonattr", "volattr", "dirattr", "fileattr", "forkattr")]

        wanted = AttrList(5, 0, 0, 0, 0, 0, 0x8)
        buffer = ctypes.create_string_buffer(64)
        getattrlist.argtypes = [
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32,
        ]
        if getattrlist(os.fsencode(path), ctypes.byref(wanted), buffer, 64, 0x20) != 0:
            code = ctypes.get_errno()
            if code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
                return None
            raise OSError(code, os.strerror(code), str(path))
        length, = struct.unpack_from("=I", buffer)
        if length < 12:
            raise ValueError(f"getattrlist returned {length} bytes, expected 12")
        private, = struct.unpack_from("=q", buffer, 4)
        return private
    except (OSError, AttributeError, TypeError, ValueError):
        log.warning("Could not read how much deleting %s would free", path, exc_info=True)
        return None


def bytes_freed_by_deleting(path: Path) -> int:
    """How many bytes deleting ``path`` would really free.

    On a file system that clones (APFS, btrfs, XFS) the file may be a clone sharing disk blocks
    with the live database, so deleting it can free almost nothing. macOS answers that with the
    file's private size; the figure counts whole disk blocks, so it is capped at the file's size.
    Where the figure cannot be read, the file is credited its full size only in a folder known not
    to clone; where the folder clones, or that check failed, it is credited nothing. Two clones
    sharing blocks only with each other are each credited less than deleting both would free,
    which errs toward keeping backups.
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return 0  # the after-serving deleter renamed or removed it since it was listed
    if sys.platform == "darwin":
        private = _darwin_private_size(path)
        if private is not None:
            return max(0, min(private, size))
    return size if _folder_clones(path) is False else 0


#: Small enough that a step ends well inside the update's one-minute wait even where freeing a
#: GiB takes many seconds.
_DELETE_STEP_BYTES = 1 << 30

#: The step while the app serves, where a stop waits for the step in hand: the shortest wait any stop
#: gives is 15 seconds, and freeing has measured about 1 s per GiB (75.9 s for a 75.8 GiB backup), so
#: 256 MiB takes about a quarter of a second and stays inside that wait on a disk sixty times slower.
_SERVING_DELETE_STEP_BYTES = 1 << 28


def delete_backup(path: Path) -> None:
    """Delete ``path``, reporting startup progress as its blocks are freed.

    Freeing a large backup's blocks can take over a minute, and one ``unlink`` reports nothing while
    it does. The name goes first, so a stop part way never leaves a shortened file that looks like a
    backup: the system frees the rest once nothing holds the file open. A file with another name (a
    hard link) is left whole. A symlink, or a file that cannot be opened, is deleted in one step and
    logged, so what a link points to is never touched. A refused step is logged, not raised: the
    backup is already deleted, and closing the file frees the rest.
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError as error:
        log.warning("Deleting backup %s in one step: %s", path.name, error)
        path.unlink()
        return
    try:
        path.unlink()
        held = os.fstat(fd)
        if held.st_nlink:
            return
        for end in range(held.st_size - _DELETE_STEP_BYTES, 0, -_DELETE_STEP_BYTES):
            try:
                os.ftruncate(fd, end)
            except OSError as error:
                log.warning("Freeing deleted backup %s in one step: %s", path.name, error)
                return
            startup_progress.beat()
    finally:
        os.close(fd)


def shorten_backup(path: Path, stop: threading.Event) -> bool:
    """Free a superseded backup from its end, then remove it; False when ``stop`` came first.

    The caller has already given ``path`` a name no backup reader matches, and it keeps that name
    until it is empty, so a stop or a kill leaves a shortened file nothing takes for a backup and
    the next start can finish. A file with another name (a hard link) is not shortened. A symlink,
    or a file that cannot be opened, is removed in one step and logged.
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError as error:
        log.warning("Deleting backup %s in one step: %s", path.name, error)
        path.unlink()
        return True
    try:
        held = os.fstat(fd)
        if held.st_nlink == 1:
            for end in range(held.st_size - _SERVING_DELETE_STEP_BYTES, 0, -_SERVING_DELETE_STEP_BYTES):
                if stop.is_set():
                    return False
                try:
                    os.ftruncate(fd, end)
                except OSError as error:
                    log.warning("Freeing backup %s in one step: %s", path.name, error)
                    break
        if stop.is_set():
            return False
        path.unlink()
        return True
    finally:
        os.close(fd)


def next_to_delete(frees: dict[Path, int], shortfall: int) -> Path:
    """The oldest file that must go to free ``shortfall`` bytes, more than 0 and at most what all free.

    ``frees`` is what deleting each file would free, oldest first. The oldest that together free
    enough are taken, then any the rest can do without is left out, smallest first: a clone that
    frees a few kilobytes is not deleted just before a full copy that frees enough by itself.
    """
    needed: dict[Path, int] = {}
    for path, freed in frees.items():
        needed[path] = freed
        if sum(needed.values()) >= shortfall:
            break
    for path in sorted(needed, key=needed.__getitem__):
        if sum(needed.values()) - needed[path] >= shortfall:
            del needed[path]
    return next(iter(needed))


def clone_database(source: Path, target: Path, *, expected_user_version: int) -> None:
    """Snapshot ``source`` (and its WAL) into the new self-contained file ``target``.

    The caller must hold ``source``'s write lock and must not have written under it. Raises
    ``CloneUnsupported`` when cloning is not possible, leaving no target; ``CloneInconsistent`` when
    the clone does not hold the locked state; any other failure removes what it wrote and re-raises.
    """
    wal = source.with_name(f"{source.name}-wal")
    has_wal = wal.exists() and wal.stat().st_size > 0
    # Push the written pages down before cloning, whichever process wrote them.
    with span("backup_sync"):
        fsync_file(source)
        if has_wal:
            fsync_file(wal)
    with span("backup_clone"):
        _clone_file(source, target)
    target_wal = target.with_name(f"{target.name}-wal")
    try:
        if has_wal:
            with span("backup_clone"):
                _clone_file(wal, target_wal)
        snapshot = sqlite3.connect(target)
        try:
            # The first read has no -shm to use, so SQLite reads the whole cloned WAL to index it.
            with span("backup_open"):
                version = int(snapshot.execute("PRAGMA user_version").fetchone()[0])
            if version != expected_user_version:
                raise CloneInconsistent(
                    f"cloned database reads user_version {version}, expected {expected_user_version}"
                )
            if has_wal:
                # The fold makes no VM callbacks and writes only the clone's files, which no other
                # observer watches; on a large database it can run for minutes inside the write hold.
                with span("backup_fold"), startup_progress.database_io(snapshot):
                    busy, _frames, _moved = snapshot.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise sqlite3.OperationalError("could not fold the cloned WAL into the backup")
        finally:
            snapshot.close()
    except BaseException:
        for leftover in (target, target_wal, target.with_name(f"{target.name}-shm")):
            leftover.unlink(missing_ok=True)
        raise
    for leftover in (target_wal, target.with_name(f"{target.name}-shm")):
        leftover.unlink(missing_ok=True)
