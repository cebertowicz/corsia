"""What happens to one entry when something changes, or fails, while it is being removed.

Each case acts at a named moment of a real removal. Before the Deleted record, any
change or failure returns the entry; after it, only the bytes are left to go.
"""

from __future__ import annotations

from datetime import timedelta
import errno
import fcntl
import os
from pathlib import Path
import sqlite3
import stat
from types import SimpleNamespace

import pytest

from core import file_cleanup as cleanup, file_cleanup_remove as remover
from core.file_cleanup_registry import Snapshot
from core.file_cleanup_remove import settle_held
from core.workspace_scaffolding import atomic_rename_noreplace_at
from infra.database import TransactionOwnershipError
from registry import models
from registry.holding import holding_name
from registry.keep_removals import is_recorded, record_removal, removed_for_thread
from registry.keep_store import write_keep
from registry.keep_walk import DIRECTORY_FLAGS, open_directory
from registry.ownership import release_artifact
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, MOMENTS, SOON, STARTED, WHEN, agent, at, db, holding_folders, just_before, make_file, make_folder,
    register, removals, state_of, workspace,
)

BEFORE_MOVE = ["after the second walk", "before the move"]
AFTER_MOVE = ["after the move", "after the last walk", "as the lock is taken"]


# --- a Keep, a change, or a new file while it is going -----------------------

@pytest.mark.parametrize("moment", MOMENTS)
def test_a_keep_pressed_at_any_moment_before_the_record_keeps_the_entry(db, agent, at, moment):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    artifact = register(db, entry / "top.txt")
    ran = at(moment, lambda: write_keep(entry / "top.txt", kind="person", by_id="user", source="manual", db=db,
                                        at=SOON.isoformat()))

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and (entry / "sub" / "result.txt").read_text() == "work"
    assert report.removed == [] and report.refused == [] and removals(db) == []
    never_moved = moment in ("before the second walk", "after the second walk")
    assert (report.kept, report.put_back) == (([entry], []) if never_moved else ([], [entry]))
    assert state_of(db, artifact) == "active" and holding_folders(agent) == []


@pytest.mark.parametrize("moment", [*BEFORE_MOVE, "after the move"])
def test_a_file_changed_inside_at_any_moment_up_to_the_last_walk_returns_the_entry(db, agent, at, moment):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")

    def change() -> None:
        inside = entry if entry.exists() else holding_folders(agent)[0] / entry.name
        (inside / "sub" / "result.txt").write_text("changed while it was going")

    ran = at(moment, change)

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and (entry / "sub" / "result.txt").read_text() == "changed while it was going"
    assert report.put_back == [entry] and report.removed == [] and removals(db) == []
    assert holding_folders(agent) == []


@pytest.mark.parametrize("moment", BEFORE_MOVE)
def test_a_new_file_that_took_the_path_before_the_move_survives(db, agent, at, moment):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")
    artifact = register(db, entry)

    def replace() -> None:
        entry.unlink()
        entry.write_text("new")

    ran = at(moment, replace)

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and entry.read_text() == "new" and state_of(db, artifact) == "active"
    assert report.put_back == [entry] and removals(db) == []


@pytest.mark.parametrize("moment", AFTER_MOVE)
def test_a_new_file_made_between_the_move_and_the_record_survives_with_its_registration(
        db, agent, at, moment):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")
    register(db, entry)
    made: list[str] = []
    at(moment, lambda: made.append(register(db, make_file(entry, "new"))))

    report = cleanup.run_cleanup(db, now=SOON)

    assert entry.read_text() == "new" and state_of(db, made[0]) == "active"
    assert report.removed == [entry] and removals(db) == [str(entry)]  # The old one did leave.
    assert holding_folders(agent) == []


@pytest.mark.parametrize("released", [False, True])
def test_reregistration_after_the_replacement_check_preserves_the_identity(db, agent, at, released):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")
    artifact = register(db, entry)
    if released:
        release_artifact(integration="local", type="document", external_id=str(entry), actor_thread_id=AGENT,
                         authority="owner", reason="test released", source_path="test", db=db)
    db.execute("UPDATE artifact_identities SET updated_at='old' WHERE id=?", (artifact,))
    db.execute("UPDATE artifact_registrations SET updated_at='old' WHERE artifact_id=?", (artifact,))
    db.commit()

    def replace_and_register():
        make_file(entry, "replacement")
        models.register_artifact(integration="local", type="document", external_id=str(entry), path=str(entry),
                                 parent_thread_id=AGENT, retention="ephemeral", db=db)
        # The replacement may also disappear before the database lock. A fresh file check alone
        # cannot establish that the old registration still belongs to the entry in holding.
        entry.unlink()
        identity = db.execute("SELECT updated_at FROM artifact_identities WHERE id=?", (artifact,)).fetchone()
        registration = db.execute("SELECT updated_at FROM artifact_registrations WHERE artifact_id=?",
                                  (artifact,)).fetchone()
        assert (identity[0] == "old") == released
        assert registration[0] != "old"

    ran = at("as the lock is taken", replace_and_register)

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and report.removed == [entry] and state_of(db, artifact) == "active"
    assert not entry.exists() and removals(db) == [str(entry)]


def test_an_unregistered_late_replacement_can_reactivate_the_identity(db, agent, at):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")
    artifact = register(db, entry)
    ran = at("as the lock is taken", lambda: make_file(entry, "replacement"))

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and report.removed == [entry] and entry.read_text() == "replacement"
    assert state_of(db, artifact) == "tombstone"
    assert register(db, entry) == artifact and state_of(db, artifact) == "active"


@pytest.mark.parametrize("taken", [False, True])
def test_an_entry_that_must_return_never_overwrites_what_took_its_name(db, agent, at, taken):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")

    def keep() -> None:
        write_keep(entry, kind="person", by_id="user", source="manual", db=db, at=SOON.isoformat())
        if taken:
            make_file(entry, "new")

    at("after the move", keep)

    report = cleanup.run_cleanup(db, now=SOON)

    assert entry.read_text() == ("new" if taken else "old") and removals(db) == []
    if taken:  # Its own path names the new file now, so it is named where it is held.
        assert report.held == [holding_folders(agent)[0] / entry.name] and report.held[0].read_text() == "old"
    else:
        assert report.put_back == [entry]


def test_an_entry_that_is_already_gone_is_no_removal(db, agent, at):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md")
    for moment in ("before the second walk", "before the move"):
        make_file(entry)
        assert at(moment, entry.unlink) == []

        report = cleanup.run_cleanup(db, now=SOON)

        assert not entry.exists() and removals(db) == [] and holding_folders(agent) == []
        assert (report.removed, report.refused, report.unread, report.held, report.put_back) == ([], [], [], [], [])


# --- links swapped in --------------------------------------------------------

def _swap(folder: Path, target: Path) -> Path:
    aside = folder.with_name(folder.name + "-moved")
    folder.rename(aside)
    folder.symlink_to(target, target_is_directory=True)
    return aside


@pytest.mark.parametrize("moment", MOMENTS)
@pytest.mark.parametrize("which", ["the working folder", "the agent folder"])
def test_a_link_swapped_in_above_the_entry_never_leads_outside(db, workspace, agent, at, moment, which):  # noqa: F811
    entry = make_folder(agent / "working" / "old")
    outside = make_folder(workspace / "elsewhere" / "old")
    make_folder(workspace / "elsewhere" / "working" / "old")
    folder = agent / "working" if which == "the working folder" else agent
    aside: list[Path] = []
    at(moment, lambda: aside.append(_swap(folder, workspace / "elsewhere")))

    report = cleanup.run_cleanup(db, now=SOON)

    for safe in (outside, workspace / "elsewhere" / "working" / "old"):
        assert (safe / "top.txt").exists() and (safe / "sub" / "result.txt").exists()
    left = (aside[0] / entry.relative_to(folder)).exists()
    assert report.removed == ([] if left else [entry]) and removals(db) == [str(path) for path in report.removed]


def test_a_folder_inside_swapped_for_a_link_returns_the_entry(db, workspace, agent, at):  # noqa: F811
    entry = make_folder(agent / "working" / "old")
    outside = make_folder(workspace / "elsewhere")
    at("before the move", lambda: _swap(entry / "sub", outside))

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.put_back == [entry] and (outside / "top.txt").exists() and removals(db) == []


def test_deleting_by_handle_never_follows_a_link(tmp_path):
    outside = make_folder(tmp_path / "outside")
    entry = make_folder(tmp_path / "area" / "entry")
    (entry / "link").symlink_to(outside, target_is_directory=True)
    fd = os.open(tmp_path / "area", DIRECTORY_FLAGS)
    try:
        remover.remove_at(fd, "entry")
    finally:
        os.close(fd)

    assert not entry.exists() and (outside / "top.txt").exists()


# --- failures ----------------------------------------------------------------

def test_an_entry_in_a_read_only_folder_is_refused_and_stays(db, workspace, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    other = make_folder(workspace / "working" / "old")
    entry.parent.chmod(0o555)
    try:
        report = cleanup.run_cleanup(db, now=SOON)
    finally:
        entry.parent.chmod(0o755)

    assert report.refused == [entry] and report.removed == [other] and report.unread == []
    assert (entry / "top.txt").exists() and removals(db) == [str(other)]


@pytest.mark.parametrize("mode", [0, stat.S_IWUSR | stat.S_IXUSR], ids=["closed", "open to who knows a name"])
@pytest.mark.parametrize("which", ["scratch", "the agent's folder", "every agent's folder", "shared working"])
def test_a_night_takes_nothing_from_a_work_area_it_cannot_list(db, workspace, agent, which, mode):  # noqa: F811
    """In the second mode an entry could still be deleted by its name."""
    shared = make_file(workspace / "working" / "old.md")
    inside = {"scratch": (agent / "scratch", [agent / "scratch" / "old.md"]),
              "the agent's folder": (agent, [agent / "old.md"]),
              "every agent's folder": (agent.parent, [agent / "old.md", agent / "scratch" / "old.md"]),
              "shared working": (shared.parent, [shared])}
    locked, untouched = inside[which]
    elsewhere = make_file(agent / "working" / "old.md") if locked == shared.parent else shared
    for path in untouched:
        make_file(path)
    locked.chmod(mode)
    try:
        report = cleanup.run_cleanup(db, now=WHEN)
    finally:
        locked.chmod(0o755)
    assert all(path.exists() for path in untouched) and not elsewhere.exists()
    assert report.stopped is None and locked in report.unread and removals(db) == [str(elsewhere)]
    cleanup.run_cleanup(db, now=WHEN)  # Listed again, they go: nothing else was holding them.
    assert not any(path.exists() for path in untouched)


def test_a_failed_record_returns_the_entry_and_keeps_its_registration(db, agent, monkeypatch):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md")
    artifact = register(db, entry)

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(remover, "record_removal", fail)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.refused == report.put_back == [entry] and report.removed == [] and entry.exists()
    assert state_of(db, artifact) == "active" and removals(db) == []


def test_a_failure_reported_after_the_record_took_hold_still_counts_as_removed(db, agent, monkeypatch):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md")
    real = remover._record

    def recorded_then_fails(*args, **kwargs):
        assert real(*args, **kwargs)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(remover, "_record", recorded_then_fails)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [entry] and report.put_back == [] and not entry.exists()
    assert removals(db) == [str(entry)]


def test_an_entry_nobody_can_check_after_the_move_is_unread_and_not_refused(db, agent, at):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    at("after the move", lambda: (holding_folders(agent)[0] / entry.name / "sub").chmod(0))

    report = cleanup.run_cleanup(db, now=SOON)

    (entry / "sub").chmod(0o755)
    assert report.unread == report.put_back == [entry] and report.refused == [] and removals(db) == []


def test_a_recorded_entry_still_held_after_30_days_is_deleted_and_never_put_back(db, agent):  # noqa: F811
    work = agent / "working"
    path = work / "expired"
    expired = SOON - timedelta(days=31)
    held = make_folder(work / holding_name(expired) / path.name)
    record_removal(path, owner_thread_id=AGENT, is_folder=True, db=db, now=expired)
    (held / "sub").chmod(0o555)

    stuck = settle_held(db, now=SOON)

    assert stuck.undeleted == [path] and stuck.held == stuck.put_back == [] and not path.exists()
    assert is_recorded(db, path, expired) and removed_for_thread(db, AGENT, SOON) == []
    (held / "sub").chmod(0o755)
    settled = settle_held(db, now=SOON)
    assert settled.finished == [path] and settled.put_back == [] and holding_folders(agent) == []
    assert not is_recorded(db, path, expired)


def test_bytes_the_disk_will_not_delete_stay_held_and_go_at_the_next_settling(db, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    artifact = register(db, entry / "top.txt")
    (entry / "sub").chmod(0o555)

    report = cleanup.run_cleanup(db, now=SOON)

    (holding,) = holding_folders(agent)
    assert report.removed == report.undeleted == [entry] and report.held == [] and not entry.exists()
    assert removals(db) == [str(entry)] and state_of(db, artifact) == "tombstone"  # True: it has left.

    assert settle_held(db).undeleted == [entry]
    (holding / entry.name / "sub").chmod(0o755)
    settled = settle_held(db)

    assert settled.finished == [entry] and settled.undeleted == [] and holding_folders(agent) == []


def _mount(monkeypatch, folder: Path) -> None:
    """Make ``folder`` read as another volume's root, as a disk mounted there does."""
    inode = folder.stat().st_ino
    for name in ("stat", "fstat"):
        def read(*args, _real=getattr(os, name), **kwargs):
            info = _real(*args, **kwargs)
            if info.st_ino != inode:
                return info
            fields = {field: getattr(info, field) for field in dir(info) if field.startswith("st_")}
            return SimpleNamespace(**{**fields, "st_dev": info.st_dev + 1})
        monkeypatch.setattr(os, name, read)


def test_an_entry_with_another_volume_mounted_inside_is_reported_and_stays(db, agent, monkeypatch):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    _mount(monkeypatch, entry / "sub")

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.unread == [entry] and report.removed == report.put_back == [] and removals(db) == []
    assert (entry / "sub" / "result.txt").read_text() == "work"


def test_a_volume_mounted_after_the_record_is_never_deleted_into(db, agent, at, monkeypatch):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    just_before(monkeypatch, remover, "_delete", lambda: _mount(
        monkeypatch, holding_folders(agent)[0] / entry.name / "sub"))

    report = cleanup.run_cleanup(db, now=SOON)

    (holding,) = holding_folders(agent)
    assert report.undeleted == [entry] and (holding / entry.name / "sub" / "result.txt").read_text() == "work"


def test_a_real_volume_under_another_is_not_opened():
    root = os.open("/", DIRECTORY_FLAGS)
    try:
        info = os.stat("dev", dir_fd=root, follow_symlinks=False)
        if info.st_dev == os.fstat(root).st_dev:
            pytest.skip("/dev is no volume of its own here")
        with pytest.raises(OSError) as refused:
            open_directory("dev", root, info)
        assert refused.value.errno == errno.EXDEV
    finally:
        os.close(root)


# --- the record --------------------------------------------------------------

def test_a_removal_reads_the_registry_again_for_as_long_as_others_change_it(db, agent, monkeypatch):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    real, reads = Snapshot.is_current, []

    def is_current(snapshot, connection):
        reads.append(True)
        return len(reads) > 9 and real(snapshot, connection)

    monkeypatch.setattr(Snapshot, "is_current", is_current)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [entry] and len(reads) == 10 and removals(db) == [str(entry)]
    assert report.record_passes == 10


def test_a_folder_has_one_record_and_takes_what_was_registered_inside(db, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    inside = [register(db, entry / "top.txt"), register(db, entry / "sub" / "result.txt")]
    beside = register(db, make_file(agent / "working" / "draft-2" / "top.txt"))
    write_keep(agent / "working" / "draft-2", kind="agent", by_id=AGENT, source="manual", db=db)

    cleanup.run_cleanup(db, now=SOON)

    assert removals(db) == [str(entry)]
    assert [state_of(db, artifact) for artifact in inside] == ["tombstone", "tombstone"]
    assert state_of(db, beside) == "active"
    assert [row["path"] for row in removed_for_thread(db, AGENT, STARTED)] == [str(entry)]


# --- settling ----------------------------------------------------------------

def _hold(area: Path, *names: str, at=STARTED) -> Path:
    holding = area / holding_name(at)
    holding.mkdir(parents=True)
    for name in names:
        make_file(holding / name)
    return holding


def test_settling_counts_what_only_looks_like_a_holding_folder_and_leaves_it(db, workspace, agent):  # noqa: F811
    area = agent / "working"
    link = area / holding_name(SOON)
    link.symlink_to(make_folder(workspace / "elsewhere"), target_is_directory=True)
    odd = [link, make_folder(area / ".corsia-removing-notes"),
           make_file(area / holding_name(WHEN)), make_folder(area / ".corsia-removing-20261399T000000000000Z")]

    report = cleanup.run_cleanup(db, now=WHEN)

    assert sorted(report.lookalikes) == sorted(odd) and all(path.exists() for path in odd) and report.held == []
    assert report.removed == [] and report.put_back == []


def test_a_stray_file_in_a_holding_folder_stops_neither_a_return_nor_a_deletion(db, agent):  # noqa: F811
    area, loose = agent / "working", agent
    _hold(area, "draft.md", ".DS_Store")
    _hold(loose, "gone.md", ".DS_Store", at=SOON)
    record_removal(loose / "gone.md", owner_thread_id=AGENT, is_folder=False, db=db, now=SOON)

    report = settle_held(db, now=SOON)

    assert sorted(report.put_back) == sorted([area / "draft.md", area / ".DS_Store", loose / ".DS_Store"])
    assert report.finished == [loose / "gone.md"] and not (loose / "gone.md").exists()
    assert report.held == [] and holding_folders(agent) == []


def test_settling_needs_no_activation_and_clears_an_empty_holding_folder(db, agent):  # noqa: F811
    db.execute("DELETE FROM settings WHERE key='file_cleanup'")
    db.commit()
    _hold(agent / "working")
    _hold(agent, "loose.md")

    report = settle_held(db)

    assert report.put_back == [agent / "loose.md"] and (agent / "loose.md").exists()
    assert holding_folders(agent) == []


def test_settling_passes_over_a_removal_still_in_progress(db, agent):  # noqa: F811
    holding = _hold(agent / "working", "draft.md")
    fd = os.open(holding, DIRECTORY_FLAGS)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        report = settle_held(db)
    finally:
        os.close(fd)

    assert (holding / "draft.md").exists() and report.put_back == report.held == []
    assert settle_held(db).put_back == [agent / "working" / "draft.md"]


def test_one_holding_folder_that_cannot_be_read_does_not_stop_the_others(db, agent):  # noqa: F811
    locked = _hold(agent / "working", "first.md")
    _hold(agent / "working", "second.md", at=SOON)
    locked.chmod(0)
    try:
        report = settle_held(db)
    finally:
        locked.chmod(0o755)

    assert report.unread == [locked] and report.put_back == [agent / "working" / "second.md"]


def test_settling_needs_a_clean_connection(db):  # noqa: F811
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES ('open','1','t')")
    with pytest.raises(TransactionOwnershipError):
        settle_held(db)
    db.rollback()


# --- the move itself -----------------------------------------------------------

def test_a_move_between_folders_never_overwrites(tmp_path):
    source, destination = make_file(tmp_path / "a" / "x", "moved"), make_file(tmp_path / "b" / "x", "there")
    first, second = (os.open(path.parent, DIRECTORY_FLAGS) for path in (source, destination))
    try:
        with pytest.raises(FileExistsError):
            atomic_rename_noreplace_at(first, "x", "x", destination_fd=second)
        assert (source.read_text(), destination.read_text()) == ("moved", "there")
        atomic_rename_noreplace_at(first, "x", "y", destination_fd=second)
    finally:
        os.close(first)
        os.close(second)
    assert (tmp_path / "b" / "y").read_text() == "moved" and not source.exists()
