"""Undoing an adoption must fit on the disk the adoption left, whatever backup the migration took."""

from __future__ import annotations

import errno
import logging
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

import infra.adoption_snapshot as snapshots
from infra.sqlite_clone import CloneInconsistent, CloneUnsupported, clone_database
from tests.test_sqlite_clone import _supports_clone, _wal_database


def _adopted_then_migrated(tmp_path: Path) -> tuple[Path, Path]:
    """A state root whose snapshot was taken before the newer app changed the database."""
    state = tmp_path / "state"
    state.mkdir()
    _wal_database(state / "corsia.db", 7).close()
    snapshot = snapshots.create_adoption_snapshot(state)
    return state, snapshot


def _change_as_the_new_app(database: Path) -> None:
    with closing(sqlite3.connect(database, isolation_level=None)) as conn:
        conn.execute("DELETE FROM t")
        conn.execute("PRAGMA user_version=8")


def _assert_put_back(database: Path) -> None:
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 500


def test_a_restore_after_a_cloned_backup_needs_no_room_for_a_second_copy(tmp_path, monkeypatch):
    """The kept backup shares the live database's blocks, so deleting that database frees almost
    nothing: a restore that copies pages runs out of room with the live database already gone."""
    if not _supports_clone(tmp_path):
        pytest.skip("this file system cannot clone; the fallback test covers it")
    state, snapshot = _adopted_then_migrated(tmp_path)
    database = state / "corsia.db"
    backup = state / "corsia.db.pre-migration-v7-20260101T000000Z.bak"
    with closing(sqlite3.connect(database, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        clone_database(database, backup, expected_user_version=7)
    _change_as_the_new_app(database)
    saved = snapshot / "corsia.db"
    real_connect = sqlite3.connect

    class NoRoomForPages(sqlite3.Connection):
        def backup(self, *_args, **_kwargs):
            raise OSError(errno.ENOSPC, "No space left on device")

    def connect(target, *args, **kwargs):
        if Path(target) == saved.resolve():
            kwargs["factory"] = NoRoomForPages
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    snapshots.restore_adoption_snapshot(state, snapshot)
    monkeypatch.setattr(sqlite3, "connect", real_connect)

    _assert_put_back(database)
    _assert_put_back(saved)  # still there for another attempt
    assert backup.exists()
    assert sorted(path.name for path in snapshot.iterdir()) == ["corsia.db", "files"]
    assert not list(state.glob(".corsia.db.adoption-restore*"))


@pytest.mark.parametrize("failure", [
    CloneUnsupported("no clone here"),
    OSError(errno.EIO, "Input/output error"),
    sqlite3.OperationalError("disk I/O error"),
    CloneInconsistent("wrong version"),
])
def test_a_restore_that_cannot_clone_copies_pages_and_says_why(tmp_path, monkeypatch, caplog, failure):
    state, snapshot = _adopted_then_migrated(tmp_path)
    _change_as_the_new_app(state / "corsia.db")

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(snapshots, "clone_database", fail)
    with caplog.at_level(logging.INFO, logger=snapshots.__name__):
        snapshots.restore_adoption_snapshot(state, snapshot)

    _assert_put_back(state / "corsia.db")
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert str(failure) in caplog.text


def test_the_reason_leaves_the_process_the_app_runs(tmp_path):
    """The app runs the restore through ``python -c`` with no logging set up and reads its stderr."""
    state, snapshot = _adopted_then_migrated(tmp_path)
    _change_as_the_new_app(state / "corsia.db")
    program = (
        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1])\n"
        "import infra.adoption_snapshot as snapshots\n"
        "def fail(*_args, **_kwargs): raise snapshots.CloneUnsupported('no clone here')\n"
        "snapshots.clone_database = fail\n"
        "snapshots.restore_adoption_snapshot(Path(sys.argv[2]), Path(sys.argv[3]))\n"
    )
    backend = Path(snapshots.__file__).resolve().parents[1]
    finished = subprocess.run(
        [sys.executable, "-B", "-c", program, str(backend), str(state), str(snapshot)],
        capture_output=True, text=True, check=True,
    )

    _assert_put_back(state / "corsia.db")
    assert "no clone here" in finished.stderr
