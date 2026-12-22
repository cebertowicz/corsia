"""What an older pre-migration backup is worth to the room check: only what deleting it frees."""

from __future__ import annotations

import errno
import logging
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

import infra.database_migrations as migrations
import infra.sqlite_clone as sqlite_clone
from infra.database_migrations import migrate_to_current
from tests.test_sqlite_clone import _free_space, _supports_clone, _wal_database, ladder  # noqa: F401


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


def test_page_copied_old_backups_are_still_credited_in_full(tmp_path, ladder, monkeypatch):
    """The same setup with ordinary copies: they still count for their whole size and are pruned."""
    if sys.platform != "darwin" and _supports_clone(tmp_path):
        pytest.skip("this file system clones and reports no private size: full copies are credited nothing")
    def fail_clone(*_args, **_kwargs):
        raise OSError("clone failed")

    monkeypatch.setattr(migrations, "clone_database", fail_clone)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    _checkpoint_then_commit(writer)
    wal_bytes = Path(f"{source}-wal").stat().st_size
    old = []
    for stamp in ("20260101T000000Z", "20260201T000000Z"):
        target = source.with_name(f"{source.name}.pre-migration-v3-{stamp}.bak")
        shutil.copyfile(source, target)
        old.append(target)
    newest = source.with_name(f"{source.name}.pre-migration-v3-20260301T000000Z.bak")
    shutil.copyfile(source, newest)

    _free_space(monkeypatch, room=wal_bytes)
    conn = sqlite3.connect(source)
    try:
        with pytest.raises(migrations.MigrationError, match="not enough free space"):
            migrate_to_current(conn, 4)
    finally:
        conn.close()
        writer.close()
    # The refusal after the deletion loop is an artifact of the mocked free space, which does not
    # grow when files go; what matters is that the older backups are credited and pruned.
    assert not any(path.exists() for path in old), "an ordinary backup frees its whole size; it must be pruned"
    assert newest.exists(), "the newest backup is never deleted"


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
    assert [record.exc_info[1].errno for record in caplog.records] == [errno.ENOSPC]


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
    assert [record.exc_info[1].errno for record in caplog.records] == ([code] if logged else [])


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


@pytest.mark.parametrize("clones", [True, False])
def test_adoption_is_told_the_need_of_the_smaller_backup(tmp_path, monkeypatch, clones):
    """Adoption adds this need to its own snapshot's, so it must not ask a copy's room where a clone fits."""
    source = tmp_path / "live.db"
    source.write_bytes(b"x" * 1000)
    Path(f"{source}-wal").write_bytes(b"x" * 10)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: clones)
    _free_space(monkeypatch, room=5, reserve=100)
    need = 100 + (10 if clones else int(1010 * migrations._BACKUP_MIN_FREE_RATIO))
    assert migrations.backup_room(source) == (need, 105)
