"""What an older pre-migration backup is worth to the room check: only what deleting it frees."""

from __future__ import annotations

import errno
import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import infra.database_migrations as migrations
import infra.sqlite_clone as sqlite_clone
from infra.database_migrations import migrate_to_current
from tests.test_sqlite_clone import _free_space, _supports_clone, _wal_database, ladder  # noqa: F401


def _logged_errnos(caplog) -> list[int]:
    """The error codes this module logged; caplog also holds whatever other loggers wrote meanwhile."""
    return [record.exc_info[1].errno for record in caplog.records if record.name == sqlite_clone.__name__]


def _checkpoint_then_commit(writer: sqlite3.Connection) -> None:
    """Push the pages into the database file, then leave one commit in the WAL.

    The room arithmetic is dominated by the database file's own size, so the older
    backups made from it must be near its real size; a fresh ``_wal_database``
    leaves almost everything in the WAL and its main file too small to matter.
    """
    assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    writer.execute("INSERT INTO t (label) VALUES ('pending')")
    assert Path(f"{writer.execute('PRAGMA database_list').fetchone()[2]}-wal").stat().st_size > 0


def test_cloned_old_backups_are_not_credited_for_room_they_do_not_free(tmp_path, ladder, monkeypatch):
    """A clone sharing the database's blocks frees almost nothing: the room check must refuse
    before pruning it, or the backups are deleted for nothing and the migration refuses anyway."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone; the fallback test covers it")
    def fail_clone(*_args, **_kwargs):
        raise OSError("clone failed")

    monkeypatch.setattr(migrations, "clone_database", fail_clone)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    _checkpoint_then_commit(writer)
    wal_bytes = Path(f"{source}-wal").stat().st_size
    backups = []
    for stamp in ("20260101T000000Z", "20260201T000000Z", "20260301T000000Z"):
        target = source.with_name(f"{source.name}.pre-migration-v3-{stamp}.bak")
        sqlite_clone._clone_file(source, target)
        backups.append(target)

    # No room for the clone either: the check before an update refuses too.
    _free_space(monkeypatch, room=wal_bytes - 1)
    with pytest.raises(migrations.BackupRoomError, match="not enough free space"):
        migrations.require_backup_room(source, 3)

    # Room for the clone attempt but not the page copy that replaces a failed one: the file sizes
    # of the older backups would cover a copy, but the copies are clones and free almost nothing.
    _free_space(monkeypatch, room=wal_bytes)
    conn = sqlite3.connect(source)
    try:
        with pytest.raises(migrations.MigrationError, match="not enough free space"):
            migrate_to_current(conn, 4)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        conn.close()
        writer.close()
    assert all(path.exists() for path in backups), "a cloned backup frees nothing; none may be pruned"


def test_page_copied_old_backups_are_still_credited_in_full(tmp_path, monkeypatch):
    """Ordinary copies still count for their whole size: both older ones go to make the room."""
    if sys.platform != "darwin" and _supports_clone(tmp_path):
        pytest.skip("this file system clones and reports no private size: full copies are credited nothing")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    try:
        _checkpoint_then_commit(writer)
        *old, newest = (
            tmp_path / f"live.db.pre-migration-v3-2026010{day}T000000Z.bak" for day in (1, 2, 3)
        )
        for path in (*old, newest):
            path.write_bytes(source.read_bytes())
        _free_space_that_grows(monkeypatch, tmp_path, room=Path(f"{source}-wal").stat().st_size)
        migrations._ensure_backup_room(source, 3)
    finally:
        writer.close()
    assert not any(path.exists() for path in old), "an ordinary backup frees its whole size; it must be pruned"
    assert newest.exists(), "the newest backup is never deleted"


def _live_with_old_backups(folder: Path, count: int = 3) -> Path:
    """A database file with full-size older backups; its room check never opens either."""
    source = folder / "live.db"
    source.write_bytes(b"x" * 8192)
    for day in range(1, count + 1):
        (folder / f"live.db.pre-migration-v3-2026010{day}T000000Z.bak").write_bytes(b"x" * 8192)
    return source


@pytest.mark.parametrize(("clones", "room"), [(True, 0), (False, 10 * 8192)])
def test_the_update_check_reads_no_backups_freed_bytes_when_a_backup_already_fits(
    tmp_path, monkeypatch, clones, room,
):
    """macOS took minutes to say what deleting a large cloned backup frees, and an update waits on
    this check before it asks running work to stop. A clone or a copy that fits needs no such answer."""
    source = _live_with_old_backups(tmp_path)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: clones)
    read = []
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda path: read.append(path) or 0)
    _free_space(monkeypatch, room=room)

    migrations.require_backup_room(source, 3)

    assert read == []


def test_the_update_check_still_counts_old_copies_when_not_even_a_clone_fits(tmp_path, monkeypatch):
    """With less than the reserve free, deleting older full copies can still make a copy's room."""
    source = _live_with_old_backups(tmp_path)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: True)
    _free_space(monkeypatch, room=-1)

    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda path: path.stat().st_size)
    migrations.require_backup_room(source, 3)

    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda _path: 0)
    with pytest.raises(migrations.BackupRoomError, match="share the database's disk blocks") as refused:
        migrations.require_backup_room(source, 3)
    assert refused.value.needed_bytes == migrations._clone_room(source)


def test_a_clone_that_fits_once_the_old_backups_are_read_is_not_refused(tmp_path, monkeypatch):
    """Running work goes on while macOS answers, so the write-ahead log can shrink meanwhile. The
    clone's need must be weighed again then, not only named in a refusal its own figures contradict."""
    source = _live_with_old_backups(tmp_path)
    wal = Path(f"{source}-wal")
    wal.write_bytes(b"x" * 4096)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: True)
    _free_space(monkeypatch, room=1024)
    read = []

    def shrink_the_log(path):
        read.append(path)
        wal.write_bytes(b"")
        return 0

    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", shrink_the_log)
    migrations.require_backup_room(source, 3)

    assert read, "neither backup fitted at first, so the old backups had to be read"


def test_the_unreadable_private_size_falls_back_on_the_folder_and_caps_at_the_size(tmp_path, monkeypatch):
    """Where the private size cannot be read: 0 in a clone-capable folder, else the file's size."""
    monkeypatch.setattr(sys, "platform", "darwin")
    small = tmp_path / "live.db.pre-migration-v3-20260101T000000Z.bak"
    small.write_bytes(b"x" * 100)
    monkeypatch.setattr(sqlite_clone, "_darwin_private_size", lambda _path: None)
    monkeypatch.setattr(sqlite_clone, "_folder_clones", lambda _path: True)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 0
    monkeypatch.setattr(sqlite_clone, "_folder_clones", lambda _path: False)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 100
    # The private size counts whole disk blocks, so a 100-byte file could report 4096.
    monkeypatch.setattr(sqlite_clone, "_darwin_private_size", lambda _path: 4096)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 100


def test_a_folder_check_that_failed_credits_nothing(tmp_path, monkeypatch, caplog):
    """A full disk can fail the check, and says nothing about whether the folder clones."""
    def full(_source, _target):
        raise OSError(errno.ENOSPC, "No space left on device")

    backup = tmp_path / "live.db.pre-migration-v3-20260101T000000Z.bak"
    backup.write_bytes(b"x" * 100)
    monkeypatch.setattr(sqlite_clone, "_darwin_private_size", lambda _path: None)
    monkeypatch.setattr(sqlite_clone, "_clone_file", full)
    with caplog.at_level(logging.WARNING, logger=sqlite_clone.__name__):
        assert sqlite_clone.bytes_freed_by_deleting(backup) == 0
    assert _logged_errnos(caplog) == [errno.ENOSPC]


@pytest.mark.parametrize("code, logged", [
    (errno.ENOTSUP, False), (errno.EINVAL, False), (errno.EIO, True), (errno.EACCES, True),
])
def test_a_failed_private_size_read_is_logged_unless_the_volume_has_none(tmp_path, monkeypatch, caplog, code, logged):
    def getattrlist(*_args):
        sqlite_clone.ctypes.set_errno(code)
        return -1

    libc = type("Libc", (), {"getattrlist": getattrlist})
    monkeypatch.setattr(sqlite_clone.ctypes, "CDLL", lambda *_args, **_kwargs: libc)
    with caplog.at_level(logging.WARNING, logger=sqlite_clone.__name__):
        assert sqlite_clone._darwin_private_size(tmp_path / "backup") is None
    assert _logged_errnos(caplog) == ([code] if logged else [])


def test_making_room_keeps_a_backup_whose_deletion_frees_nothing(tmp_path, monkeypatch):
    """Oldest first, but a clone among full copies is passed over: deleting it gains no room."""
    source = tmp_path / "live.db"
    source.write_bytes(b"x" * 1000)
    clone, copied, newest = (
        tmp_path / f"live.db.pre-migration-v3-2026010{day}T000000Z.bak" for day in (1, 2, 3)
    )
    for path in (clone, copied, newest):
        path.write_bytes(b"x" * 1000)
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda path: 0 if path == clone else 1000)
    _free_space(monkeypatch, room=int(1000 * migrations._BACKUP_MIN_FREE_RATIO) - 1000)
    with pytest.raises(migrations.BackupRoomError):  # the mocked free space does not grow
        migrations._ensure_backup_room(source, 3)
    assert clone.exists() and newest.exists() and not copied.exists()


def _free_space_that_grows(monkeypatch, folder: Path, *, room: int, reserve: int = 1024) -> None:
    """Free space that starts at ``room`` past the reserve and grows by what each deletion frees."""
    credits = {path: migrations.bytes_freed_by_deleting(path) for path in folder.glob("*.bak")}
    monkeypatch.setattr(migrations, "_BACKUP_FREE_FLOOR_BYTES", reserve)
    monkeypatch.setattr(migrations.shutil, "disk_usage", lambda _path: SimpleNamespace(
        free=reserve + room + sum(freed for path, freed in credits.items() if not path.exists()),
    ))


def test_making_room_keeps_a_clone_that_frees_almost_nothing(tmp_path, monkeypatch):
    """A clone made with a commit in the log owns only the pages that commit changed. As the oldest
    backup it was deleted for those few kilobytes, just before the full copy that makes the room."""
    if sys.platform != "darwin" or not _supports_clone(tmp_path):
        pytest.skip("only macOS reports what deleting a clone would free")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    writer.executemany("INSERT INTO t (label) VALUES (?)", [("x" * 1000,) for _ in range(2000)])
    _checkpoint_then_commit(writer)
    clone, copied, newest = (
        tmp_path / f"live.db.pre-migration-v3-2026010{day}T000000Z.bak" for day in (1, 2, 3)
    )
    try:
        writer.execute("BEGIN IMMEDIATE")
        try:
            sqlite_clone.clone_database(source, clone, expected_user_version=3)
        finally:
            writer.execute("ROLLBACK")
        for path in (copied, newest):
            path.write_bytes(source.read_bytes())
        size = source.stat().st_size
        assert 0 < migrations.bytes_freed_by_deleting(clone) < size // 10
        assert migrations.bytes_freed_by_deleting(copied) == size

        needed = int(migrations._database_bytes(source) * migrations._BACKUP_MIN_FREE_RATIO)
        _free_space_that_grows(monkeypatch, tmp_path, room=needed - size)
        migrations._ensure_backup_room(source, 3)
    finally:
        writer.close()
    assert clone.exists() and newest.exists() and not copied.exists()


@pytest.mark.parametrize("credited, freed, short, deleted", [
    ([10, 10, 10], [10, 10, 10], 10, [0]),  # equal copies: the oldest goes
    ([10, 10, 10], [10, 10, 10], 15, [0, 1]),
    ([1, 10, 10], [1, 10, 10], 10, [1]),  # the near-empty oldest is not needed
    ([1, 10, 10], [1, 10, 10], 11, [0, 1]),  # it is needed here
    ([1, 2, 10], [1, 2, 10], 10, [2]),
    ([0, 1, 1], [0, 1, 1], 10, None),  # not enough in all: refused, nothing goes
    ([1, 10, 10], [1, 8, 10], 10, [1, 2]),  # the first freed less: the next is chosen for what is left
    ([1, 10, 10], [1, 0, 10], 20, None),  # the first freed nothing and the rest cannot: no more go
])
def test_only_the_backups_needed_for_the_room_are_deleted(tmp_path, monkeypatch, credited, freed, short, deleted):
    source = tmp_path / "live.db"
    source.write_bytes(b"x" * 1000)
    backups = [tmp_path / f"live.db.pre-migration-v3-2026010{day}T000000Z.bak" for day in range(1, 5)]
    for path in backups:
        path.write_bytes(b"x")
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda path: credited[backups.index(path)])
    required = migrations._backup_room_state(source)[0]
    monkeypatch.setattr(migrations.shutil, "disk_usage", lambda _path: SimpleNamespace(
        free=required - short + sum(size for path, size in zip(backups, freed) if not path.exists()),
    ))
    if deleted is None:
        with pytest.raises(migrations.BackupRoomError):
            migrations._ensure_backup_room(source, 3)
        deleted = [index for index, size in enumerate(credited) if size != freed[index]]
    else:
        migrations._ensure_backup_room(source, 3)
    assert [index for index, path in enumerate(backups) if not path.exists()] == deleted


@pytest.mark.parametrize("clones", [True, False])
def test_take_over_is_told_a_page_copys_need_even_where_a_clone_would_fit(tmp_path, monkeypatch, clones):
    """Restoring its snapshot writes a full copy, and a cloned backup leaves no room behind for one."""
    source = tmp_path / "live.db"
    source.write_bytes(b"x" * 1000)
    Path(f"{source}-wal").write_bytes(b"x" * 10)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: clones)
    _free_space(monkeypatch, room=5, reserve=100)
    need = 100 + int(1010 * migrations._BACKUP_MIN_FREE_RATIO)
    assert migrations.backup_room(source) == (need, 105)
