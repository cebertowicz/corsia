"""What happens to one entry when something changes, or fails, while it is being removed.

Each case acts at a named moment of a real removal. Before the Deleted record, any
change or failure returns the entry; after it, only the bytes are left to go.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import sqlite3

import pytest

from core import file_cleanup as cleanup, file_cleanup_remove as remover
from core.file_cleanup_remove import settle_held
from core.workspace_scaffolding import atomic_rename_noreplace_at
from infra.database import TransactionOwnershipError
from registry.holding import holding_name
from registry.keep_removals import removed_for_thread
from registry.keep_store import write_keep
from registry.keep_walk import DIRECTORY_FLAGS
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, SOON, STARTED, WHEN, agent, db, holding_folders, just_before, make_file, make_folder, register,
    removals, state_of, workspace,
)

#: Each moment between the night's first walk and the record: (module, function, act after it).
MOMENTS = {
    "before the second walk": (cleanup, "remove_entry", False),
    "after the second walk": (remover, "walk_at", True),
    "before the move": (remover, "_holding_folder", False),
    "after the move": (remover, "_unchanged", False),
    "after the last walk": (remover, "_record", False),
}
BEFORE_MOVE = ["after the second walk", "before the move"]
AFTER_MOVE = ["after the move", "after the last walk"]


@pytest.fixture
def at(monkeypatch):
    """Run an action once at a named moment of the next removal."""
    def arrange(moment: str, action) -> list:
        module, name, after = MOMENTS[moment]
        return just_before(monkeypatch, module, name, action, after=after)
    return arrange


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
    assert (report.held if taken else report.put_back) == [entry]
    if taken:
        assert (holding_folders(agent)[0] / entry.name).read_text() == "old"


def test_a_repository_registered_after_the_move_returns_the_entry(db, workspace, agent, at):  # noqa: F811
    entry = make_folder(agent / "working" / "code")
    home = workspace / "projects" / "example"
    home.mkdir(parents=True)
    repo = workspace / "repo"
    make_file(repo / ".git" / "worktrees" / "copy" / "gitdir", str(entry / "sub" / ".git"))

    def add() -> None:
        db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
                   "VALUES ('p','example',?,'active','t','t')", (str(home),))
        db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','repo',?)",
                   (str(repo),))
        db.commit()

    at("after the last walk", add)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.put_back == [entry] and (entry / "top.txt").exists() and removals(db) == []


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


def test_bytes_the_disk_will_not_delete_stay_held_and_go_at_the_next_settling(db, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    artifact = register(db, entry / "top.txt")
    (entry / "sub").chmod(0o555)

    report = cleanup.run_cleanup(db, now=SOON)

    (holding,) = holding_folders(agent)
    assert report.removed == report.held == [entry] and not entry.exists()
    assert removals(db) == [str(entry)] and state_of(db, artifact) == "tombstone"  # True: it has left.

    assert settle_held(db).held == [entry]
    (holding / entry.name / "sub").chmod(0o755)
    settled = settle_held(db)

    assert settled.finished == [entry] and settled.held == [] and holding_folders(agent) == []


# --- the record --------------------------------------------------------------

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


def test_settling_leaves_alone_what_only_looks_like_a_holding_folder(db, workspace, agent):  # noqa: F811
    area = agent / "working"
    link = area / holding_name(SOON)
    link.symlink_to(make_folder(workspace / "elsewhere"), target_is_directory=True)
    odd = [link, make_folder(area / ".corsia-removing-notes"), _hold(area, "one", "two"),
           make_file(area / holding_name(WHEN)), make_folder(area / ".corsia-removing-20261399T000000000000Z")]

    report = cleanup.run_cleanup(db, now=WHEN)

    assert sorted(report.left_alone) == sorted(odd) and all(path.exists() for path in odd)
    assert report.removed == [] and report.put_back == []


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

    assert (holding / "draft.md").exists() and report.put_back == report.held == report.left_alone == []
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
