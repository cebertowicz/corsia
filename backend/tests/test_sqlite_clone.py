"""The pre-migration backup's clone path: a consistent, self-contained snapshot, or a clean fallback."""

from __future__ import annotations

import errno
import json
import logging
import shutil
import sqlite3
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import infra.sqlite_clone as sqlite_clone
import infra.startup_progress as startup_progress
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.sqlite_clone import CloneInconsistent, CloneUnsupported, clone_database


@pytest.fixture
def ladder():
    """Register migration steps for one test and restore the real ladder."""
    original = dict(MIGRATIONS)
    MIGRATIONS.clear()
    yield MIGRATIONS
    MIGRATIONS.clear()
    MIGRATIONS.update(original)


def _wal_database(path: Path, version: int) -> sqlite3.Connection:
    """A WAL database whose last commits are still only in its WAL, as on a live host."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, label TEXT)")
    conn.execute(f"PRAGMA user_version={version}")
    conn.executemany("INSERT INTO t (label) VALUES (?)", [(f"row {i}",) for i in range(500)])
    assert Path(f"{path}-wal").stat().st_size > 0
    return conn


def _supports_clone(tmp_path: Path) -> bool:
    probe = tmp_path / "probe"
    probe.write_bytes(b"x")
    try:
        sqlite_clone._clone_file(probe, tmp_path / "probe-clone")
    except CloneUnsupported:
        return False
    return True


def test_a_clone_under_the_write_lock_is_a_self_contained_snapshot(tmp_path):
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone; the fallback test covers it")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 7)
    holder = sqlite3.connect(source, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    target = tmp_path / "live.db.bak"
    try:
        clone_database(source, target, expected_user_version=7)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
        writer.close()

    assert not Path(f"{target}-wal").exists()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    backup = sqlite3.connect(target)
    try:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 7
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        backup.close()


def test_folding_the_cloned_wal_publishes_startup_progress(tmp_path, monkeypatch):
    """The fold writes only the clone's files and makes no VM calls; their changes must still advance seq."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    runtime = tmp_path / "runtime"
    source = tmp_path / "live.db"
    target = tmp_path / "live.db.bak"
    writer = _wal_database(source, 7)
    monkeypatch.setattr(startup_progress, "FILE_ACTIVITY_SECONDS", 0.001)
    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    folds: list[tuple[int, int]] = []

    def seq() -> int:
        return json.loads(startup_progress.path(runtime).read_text())["seq"]

    class FoldingSnapshot(sqlite3.Connection):
        def execute(self, sql, *args):
            if "wal_checkpoint" not in sql:
                return super().execute(sql, *args)
            before = seq()
            cursor = super().execute(sql, *args)
            # SQLite exposes no hook inside the checkpoint; wait here, still inside the fold, for the
            # observer to publish the clone's file change, as it would during a long fold.
            deadline = time.monotonic() + 5
            while seq() == before and time.monotonic() < deadline:
                time.sleep(0.001)
            folds.append((before, seq()))
            return cursor

    class Sqlite:
        def __getattr__(self, name):
            return getattr(sqlite3, name)

        def connect(self, database, *args, **kwargs):
            return sqlite3.connect(database, *args, factory=FoldingSnapshot, **kwargs)

    monkeypatch.setattr(sqlite_clone, "sqlite3", Sqlite())
    holder = sqlite3.connect(source, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    startup_progress.begin(runtime)
    try:
        clone_database(source, target, expected_user_version=7)
    finally:
        startup_progress._state = None
        holder.execute("ROLLBACK")
        holder.close()
        writer.close()

    assert len(folds) == 1, "the cloned WAL must have been folded"
    before, after = folds[0]
    assert after > before, "folding the clone published no startup progress"


def test_a_passive_checkpoint_between_the_two_clones_does_not_change_the_snapshot(tmp_path, monkeypatch):
    """Another connection may checkpoint while the lock is held; the cloned WAL still replays those pages."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 7)
    writer.execute("UPDATE t SET label = 'final ' || id")
    checkpointer = sqlite3.connect(source, isolation_level=None)
    real_clone = sqlite_clone._clone_file
    moved: list[int] = []

    def clone_then_checkpoint(src, dst):
        real_clone(src, dst)
        if not moved:
            _busy, _frames, backfilled = checkpointer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            moved.append(backfilled)

    monkeypatch.setattr(sqlite_clone, "_clone_file", clone_then_checkpoint)
    holder = sqlite3.connect(source, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    target = tmp_path / "live.db.bak"
    try:
        clone_database(source, target, expected_user_version=7)
    finally:
        holder.execute("ROLLBACK")
        for conn in (holder, checkpointer, writer):
            conn.close()

    assert moved and moved[0] > 0, "the checkpoint must have written WAL pages into the live file"
    backup = sqlite3.connect(target)
    try:
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.execute("SELECT count(*) FROM t WHERE label LIKE 'final %'").fetchone()[0] == 500
    finally:
        backup.close()


def test_a_clone_reading_the_wrong_version_leaves_nothing_behind(tmp_path):
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    source = tmp_path / "live.db"
    _wal_database(source, 7).close()
    target = tmp_path / "live.db.bak"

    with pytest.raises(CloneInconsistent, match="user_version 7"):
        clone_database(source, target, expected_user_version=8)

    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("live.db.bak")) == []


def test_without_a_clone_the_migration_still_backs_up_by_copying_pages(tmp_path, ladder, monkeypatch):
    def refuse(_source, _target):
        raise CloneUnsupported("test file system")

    monkeypatch.setattr(sqlite_clone, "_clone_file", refuse)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    writer.close()

    conn = sqlite3.connect(source)
    try:
        result = migrate_to_current(conn, 4)
    finally:
        conn.close()

    backup = sqlite3.connect(result.backup_path)
    try:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500
        assert backup.execute("SELECT count(*) FROM sqlite_master WHERE name='migrated'").fetchone()[0] == 0
    finally:
        backup.close()


@pytest.mark.parametrize("error_type", [sqlite3.OperationalError, OSError])
def test_clone_failure_falls_back_to_readable_backup(tmp_path, ladder, monkeypatch, caplog, error_type):
    import infra.database_migrations as migrations

    def fail_clone(*_args, **_kwargs):
        raise error_type("clone failed")

    monkeypatch.setattr(migrations, "clone_database", fail_clone)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    _wal_database(source, 3).close()
    with caplog.at_level(logging.WARNING, logger=migrations.__name__):
        conn = sqlite3.connect(source)
        try:
            result = migrate_to_current(conn, 4)
        finally:
            conn.close()
    assert result.backup_path is not None and result.backup_path.exists()
    with sqlite3.connect(result.backup_path) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500
    assert any(record.levelno == logging.WARNING and record.exc_info
               and isinstance(record.exc_info[1], error_type) for record in caplog.records)


def test_clone_keyboard_interrupt_propagates(tmp_path, ladder, monkeypatch):
    import infra.database_migrations as migrations

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(migrations, "clone_database", interrupt)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    _wal_database(source, 3).close()
    conn = sqlite3.connect(source)
    try:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(KeyboardInterrupt):
            migrations._write_backup(conn, 3)
    finally:
        conn.rollback()
        conn.close()


def test_an_inconsistent_clone_stops_the_migration(tmp_path, ladder, monkeypatch):
    """A clone that misses the locked state breaks the snapshot reasoning; it must not pass as a warning."""
    import infra.database_migrations as migrations

    real_clone = sqlite_clone.clone_database

    def wrong_version(source, target, *, expected_user_version):
        return real_clone(source, target, expected_user_version=expected_user_version + 1)

    monkeypatch.setattr(sqlite_clone, "_clone_file", shutil.copyfile)
    monkeypatch.setattr(migrations, "clone_database", wrong_version)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    conn = sqlite3.connect(source)
    try:
        with pytest.raises(migrations.MigrationError, match="rolled back") as stopped:
            migrate_to_current(conn, 4)
        assert isinstance(stopped.value.__cause__, CloneInconsistent)
    finally:
        conn.close()
        writer.close()
    assert [p.name for p in tmp_path.iterdir() if ".pre-migration-" in p.name] == []
    with sqlite3.connect(source) as live:
        assert live.execute("PRAGMA user_version").fetchone()[0] == 3


def test_fold_failure_cleans_clone_before_page_copy(tmp_path, ladder, monkeypatch, caplog):
    import infra.database_migrations as migrations

    readers: list[sqlite3.Connection] = []

    def copy_then_hold_a_reader(source, target):
        # A reader open on the clone when it is folded makes wal_checkpoint(TRUNCATE) report busy.
        shutil.copyfile(source, target)
        if str(target).endswith("-wal"):
            reader = sqlite3.connect(str(target)[: -len("-wal")], isolation_level=None)
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM t").fetchone()
            readers.append(reader)

    monkeypatch.setattr(sqlite_clone, "_clone_file", copy_then_hold_a_reader)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    conn = sqlite3.connect(source)
    try:
        with caplog.at_level(logging.WARNING, logger=migrations.__name__):
            result = migrate_to_current(conn, 4)
    finally:
        for open_conn in (*readers, conn, writer):
            open_conn.close()
    assert readers, "the fold must have run against a cloned WAL"
    assert any(record.exc_info and "could not fold" in str(record.exc_info[1])
               for record in caplog.records)
    assert result.backup_path is not None and result.backup_path.exists()
    assert not Path(f"{result.backup_path}-wal").exists()
    assert not Path(f"{result.backup_path}-shm").exists()
    with sqlite3.connect(result.backup_path) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500


def test_a_clone_backup_skips_the_copy_room_check_and_its_pruning(tmp_path, ladder, monkeypatch):
    """A clone backup must take the clone path: it needs little room and prunes nothing."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    import infra.database_migrations as migrations

    def copy_room_check(*_args):
        raise AssertionError("a clone must not prune backups to make room for a full copy")

    monkeypatch.setattr(migrations, "_ensure_backup_room", copy_room_check)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    _wal_database(source, 3).close()

    conn = sqlite3.connect(source)
    try:
        assert migrate_to_current(conn, 4).backup_path is not None
    finally:
        conn.close()


def test_without_room_for_the_reserve_the_copy_room_check_decides(tmp_path, ladder, monkeypatch):
    import infra.database_migrations as migrations

    monkeypatch.setattr(migrations, "_BACKUP_FREE_FLOOR_BYTES", 10**18)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    _wal_database(source, 3).close()

    conn = sqlite3.connect(source)
    try:
        with pytest.raises(migrations.MigrationError, match="not enough free space"):
            migrate_to_current(conn, 4)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        conn.close()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]


def test_a_wal_database_migrates_with_its_unfolded_commits_in_the_backup(tmp_path, ladder):
    """The end-to-end path a live host takes: last commits only in the WAL, then a migration."""
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)

    conn = sqlite3.connect(source)
    try:
        result = migrate_to_current(conn, 4)
    finally:
        conn.close()
        writer.close()

    backup = sqlite3.connect(result.backup_path)
    try:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500
        assert backup.execute("SELECT count(*) FROM sqlite_master WHERE name='migrated'").fetchone()[0] == 0
    finally:
        backup.close()


def _free_space(monkeypatch, *, room: int, reserve: int = 10**9) -> None:
    """Leave exactly ``room`` bytes free above the backup's reserve."""
    import infra.database_migrations as migrations

    monkeypatch.setattr(migrations, "_BACKUP_FREE_FLOOR_BYTES", reserve)
    monkeypatch.setattr(migrations.shutil, "disk_usage", lambda _path: SimpleNamespace(free=reserve + room))


def test_the_update_check_accepts_room_for_a_clone_where_a_copy_would_not_fit(tmp_path, ladder, monkeypatch):
    """The check once asked for a full copy's room, refusing updates whose backup would have been a clone."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    import infra.database_migrations as migrations

    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    wal_bytes = Path(f"{source}-wal").stat().st_size
    _free_space(monkeypatch, room=wal_bytes)
    required, free = migrations.backup_room(source)
    assert free < required, "a page copy must not fit, or this proves nothing"
    before = sorted(p.name for p in tmp_path.iterdir())

    migrations.require_backup_room(source, 3)
    assert sorted(p.name for p in tmp_path.iterdir()) == before, "the check must leave nothing behind"

    conn = sqlite3.connect(source)
    try:
        backup_path = migrate_to_current(conn, 4).backup_path
    finally:
        conn.close()
        writer.close()
    with sqlite3.connect(backup_path) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
        assert backup.execute("SELECT count(*) FROM t").fetchone()[0] == 500
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("clones", [True, False])
def test_with_room_for_neither_backup_the_refusal_names_the_real_figures(tmp_path, monkeypatch, clones):
    """Free is what the disk reports; needed is the smaller backup's need, less what pruning gives a copy."""
    import infra.database_migrations as migrations

    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: clones)
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    superseded = tmp_path / "live.db.pre-migration-v1-20260101T000000Z.bak"
    superseded.write_bytes(b"x" * 100)
    (tmp_path / "live.db.pre-migration-v2-20260201T000000Z.bak").write_bytes(b"x" * 100)
    wal_bytes = Path(f"{source}-wal").stat().st_size
    copy_bytes = int((source.stat().st_size + wal_bytes) * migrations._BACKUP_MIN_FREE_RATIO) - 100
    _free_space(monkeypatch, room=wal_bytes - 1)
    try:
        with pytest.raises(migrations.BackupRoomError) as refused:
            migrations.require_backup_room(source, 3)
    finally:
        writer.close()

    assert refused.value.free_bytes == 10**9 + wal_bytes - 1
    assert refused.value.needed_bytes == 10**9 + (wal_bytes if clones else copy_bytes)
    assert ("share the database's disk blocks" in str(refused.value)) is clones
    assert ("already taken off that figure" in str(refused.value)) is not clones
    assert superseded.exists()


def test_a_clone_that_fails_after_the_check_never_copies_without_room(tmp_path, ladder, monkeypatch):
    """Room for a clone is not room for the page copy that replaces a failed one."""
    import infra.database_migrations as migrations

    def fail_clone(*_args, **_kwargs):
        raise OSError("clone failed")

    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: True)
    monkeypatch.setattr(migrations, "clone_database", fail_clone)
    ladder[3] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    source = tmp_path / "live.db"
    writer = _wal_database(source, 3)
    _free_space(monkeypatch, room=Path(f"{source}-wal").stat().st_size)
    migrations.require_backup_room(source, 3)

    conn = sqlite3.connect(source)
    try:
        with pytest.raises(migrations.MigrationError, match="not enough free space"):
            migrate_to_current(conn, 4)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        conn.close()
        writer.close()
    assert not [p for p in tmp_path.iterdir() if ".pre-migration-" in p.name]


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
    import infra.database_migrations as migrations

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
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone")
    import infra.database_migrations as migrations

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
    monkeypatch.setattr(sqlite_clone, "can_clone_beside", lambda _path: True)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 0
    monkeypatch.setattr(sqlite_clone, "can_clone_beside", lambda _path: False)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 100
    # The private size counts whole disk blocks, so a 100-byte file could report 4096.
    monkeypatch.setattr(sqlite_clone, "_darwin_private_size", lambda _path: 4096)
    assert sqlite_clone.bytes_freed_by_deleting(small) == 100


@pytest.mark.parametrize("failure, logged", [
    (CloneUnsupported("test file system"), False),
    (OSError(errno.ENOSPC, "No space left on device"), True),
])
def test_the_clone_check_says_no_and_logs_only_a_real_failure(tmp_path, monkeypatch, caplog, failure, logged):
    """A check that failed is not a file system that cannot clone, so its cause must reach the log."""
    def refuse(_source, _target):
        raise failure

    monkeypatch.setattr(sqlite_clone, "_clone_file", refuse)
    with caplog.at_level(logging.WARNING, logger=sqlite_clone.__name__):
        assert sqlite_clone.can_clone_beside(tmp_path / "live.db") is False
    assert [record.exc_info[1] for record in caplog.records] == ([failure] if logged else [])
    assert list(tmp_path.iterdir()) == []
