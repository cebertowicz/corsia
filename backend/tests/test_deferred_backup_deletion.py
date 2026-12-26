"""Backups an upgrade supersedes are deleted after the server serves, a short step at a time."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

import infra.database
import infra.database_migrations as migrations
import infra.sqlite_clone as sqlite_clone
from app_startup_init import start_deferred_backup_deletion
from infra.adoption_snapshot import create_adoption_snapshot, restore_adoption_snapshot
from infra.background_tasks import background_tasks, drain

NEWEST = "test.db.pre-migration-v3-20260103T000000Z.bak"
OLD = [f"test.db.pre-migration-v{n}-2026010{n}T000000Z.bak" for n in (1, 2)]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """A database folder with two superseded backups and the newest, ten bytes each."""
    for name in [*OLD, NEWEST]:
        (tmp_path / name).write_bytes(b"old backup")
    monkeypatch.setattr(infra.database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(migrations, "_PRE_MIGRATION_BACKUPS_KEEP", 1)
    monkeypatch.setattr(sqlite_clone, "_SERVING_DELETE_STEP_BYTES", 4)
    return tmp_path


def _names(folder):
    return sorted(path.name for path in folder.iterdir())


def _upgrade(folder, *, fails=False):
    def step(conn):
        if fails:
            raise RuntimeError("step failed")

    original = dict(migrations.MIGRATIONS)
    migrations.MIGRATIONS.clear()
    migrations.MIGRATIONS[1] = step
    try:
        with closing(sqlite3.connect(folder / "test.db")) as conn:
            conn.execute("PRAGMA user_version=1")
            return migrations.migrate_to_current(conn, 2)
    finally:
        migrations.MIGRATIONS.clear()
        migrations.MIGRATIONS.update(original)


def _rename_for_deletion(folder, names):
    for name in names:
        (folder / name).rename(folder / (name + ".deleting"))


def _pruned_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Pruned ")]


def test_a_held_upgrade_deletes_nothing_until_the_deleter_runs(folder, caplog):
    caplog.set_level(logging.INFO)
    with migrations.deferred_backup_deletion():
        written = _upgrade(folder).backup_path
    superseded = [name + ".deleting" for name in [*OLD, NEWEST]]
    assert _names(folder) == sorted(["test.db", written.name, *superseded])
    assert [(folder / name).stat().st_size for name in superseded] == [10, 10, 10]
    assert migrations.pre_migration_backups(folder / "test.db") == [written]
    assert _pruned_lines(caplog) == []

    migrations.delete_deferred_backups(threading.Event())

    # The same files an upgrade that deletes before returning would leave.
    assert _names(folder) == sorted(["test.db", written.name])
    [line] = _pruned_lines(caplog)
    assert line.startswith("Pruned 3 pre-migration backup(s), reclaimed 30 bytes in ")
    migrations.delete_deferred_backups(threading.Event())
    assert len(_pruned_lines(caplog)) == 1


def test_a_new_process_deletes_what_an_upgrade_renamed(folder, monkeypatch):
    with migrations.deferred_backup_deletion():
        written = _upgrade(folder).backup_path
    # The deleter is handed nothing by the upgrade: only the names on disk tell it what to remove.
    monkeypatch.setattr(migrations, "_deferring", False)

    migrations.delete_deferred_backups(threading.Event())

    assert _names(folder) == sorted(["test.db", written.name])


def test_an_upgrade_outside_the_server_start_still_deletes_before_returning(folder):
    with migrations.deferred_backup_deletion():
        pass
    written = _upgrade(folder).backup_path
    assert _names(folder) == sorted(["test.db", written.name])


def test_a_failed_upgrade_renames_and_deletes_nothing(folder):
    with migrations.deferred_backup_deletion(), pytest.raises(migrations.MigrationError):
        _upgrade(folder, fails=True)
    assert not list(folder.glob("*.deleting"))
    assert all((folder / name).exists() for name in [*OLD, NEWEST])


def test_a_stop_leaves_a_file_no_reader_takes_for_a_backup_and_the_next_run_finishes(folder, monkeypatch):
    stop = threading.Event()
    real = os.ftruncate

    def stop_during_the_first_step(fd, length):
        real(fd, length)
        stop.set()

    monkeypatch.setattr(sqlite_clone.os, "ftruncate", stop_during_the_first_step)
    _rename_for_deletion(folder, OLD)

    migrations.delete_deferred_backups(stop)

    renamed = [name + ".deleting" for name in OLD]
    assert _names(folder) == sorted([*renamed, NEWEST])
    assert (folder / renamed[0]).stat().st_size == 6
    assert migrations.pre_migration_backups(folder / "test.db") == [folder / NEWEST]

    monkeypatch.setattr(sqlite_clone.os, "ftruncate", real)
    migrations.delete_deferred_backups()
    assert _names(folder) == [NEWEST]


def test_a_hard_linked_or_symlinked_backup_is_removed_without_being_shortened(folder, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    os.link(folder / OLD[0], elsewhere / "kept")
    (elsewhere / "target").write_bytes(b"not a backup")
    (folder / OLD[1]).unlink()
    (folder / OLD[1]).symlink_to(elsewhere / "target")
    _rename_for_deletion(folder, OLD)

    migrations.delete_deferred_backups(threading.Event())

    assert _names(folder) == [NEWEST]
    assert (elsewhere / "kept").read_bytes() == b"old backup"
    assert (elsewhere / "target").read_bytes() == b"not a backup"


def test_short_room_frees_part_deleted_backups_before_a_listed_one(folder, monkeypatch):
    leftover = folder / (OLD[0] + ".deleting")
    (folder / OLD[0]).rename(leftover)
    with closing(sqlite3.connect(folder / "test.db")) as conn:
        conn.execute("CREATE TABLE t (x)")
    monkeypatch.setattr(migrations, "_BACKUP_FREE_FLOOR_BYTES", 0)
    monkeypatch.setattr(migrations, "_BACKUP_MIN_FREE_RATIO", 1)
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda path: 10**9 if path == leftover else 0)
    monkeypatch.setattr(migrations, "can_clone_beside", lambda _source: False)
    monkeypatch.setattr(migrations, "_clone_room", lambda _source: 10**12)  # copy pages
    monkeypatch.setattr(
        migrations.shutil, "disk_usage",
        lambda _path: SimpleNamespace(free=0 if leftover.exists() else 10**12),
    )
    migrations.require_backup_room(folder / "test.db", 1)  # the check counts the leftover
    assert leftover.exists()

    written = _upgrade(folder).backup_path

    assert not leftover.exists()
    assert written.exists()


def test_an_adoption_snapshot_neither_copies_nor_restores_over_a_part_deleted_backup(folder):
    leftover = folder / (OLD[0] + ".deleting")
    (folder / OLD[0]).rename(leftover)
    (folder / "corsia.db").touch()
    for name in [leftover.name, OLD[1], NEWEST]:
        (folder / name).rename(folder / name.replace("test.db", "corsia.db"))
    leftover = folder / leftover.name.replace("test.db", "corsia.db")

    snapshot = create_adoption_snapshot(folder)
    assert list((snapshot / "files").iterdir()) == []

    restore_adoption_snapshot(folder, snapshot)
    assert leftover.read_bytes() == b"old backup"


@pytest.mark.asyncio
async def test_shutdown_finishes_while_a_deletion_step_is_in_hand(folder, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_truncate, real_delete = os.ftruncate, migrations.delete_deferred_backups

    def blocked_step(fd, length):
        entered.set()
        assert release.wait(30), "hang guard"
        real_truncate(fd, length)

    def watched_delete(stop):
        try:
            real_delete(stop)
        finally:
            finished.set()

    monkeypatch.setattr(sqlite_clone.os, "ftruncate", blocked_step)
    monkeypatch.setattr(migrations, "delete_deferred_backups", watched_delete)
    _rename_for_deletion(folder, OLD)

    start_deferred_backup_deletion()
    assert await asyncio.to_thread(entered.wait, 30)
    await drain()

    assert not finished.is_set(), "shutdown does not wait for the step in hand"
    assert not background_tasks
    release.set()
    assert await asyncio.to_thread(finished.wait, 30)
    assert _names(folder) == sorted([*(name + ".deleting" for name in OLD), NEWEST])

    monkeypatch.setattr(sqlite_clone.os, "ftruncate", real_truncate)
    real_delete()
    assert _names(folder) == [NEWEST]
