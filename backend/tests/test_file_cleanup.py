"""What the file cleanup finds due, what it leaves alone, and what it reports.

Approved file keep and cleanup design: FK1 (7 days), FK2 (what keeps an entry),
FK4 (90 days), FK7 (one Deleted record for each entry), FK9 (the rollout floor).
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path

from loguru import logger
import pytest

from core import file_cleanup as cleanup
from core.file_cleanup_state import INVENTORY, NOT_ACTIVATED, STATE_KEY, activate
from infra.database import TransactionOwnershipError, get_db
from registry import keep_walk
from registry.keep_store import write_keep
from registry.shared_principals import UI_PRINCIPAL
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, SOON, STARTED, WHEN, agent, db, holding_folders, make_file, make_folder, newest,
    register, removals, workspace,
)
from tests.registry_helpers import make_thread


def _repository(db, workspace, path: Path) -> Path:  # noqa: F811
    """Register ``path`` as a project's repository, the way the product stores one."""
    (path / ".git").mkdir(parents=True, exist_ok=True)
    home = workspace / "projects" / "example"
    home.mkdir(parents=True, exist_ok=True)
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('p','example',?,'active','t','t')", (str(home),))
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','repo',?)", (str(path),))
    db.commit()
    return path


# --- when an entry leaves ---------------------------------------------------

@pytest.mark.parametrize("offset, leaves", [(-SECOND, False), (SECOND, True)])
def test_an_unkept_entry_leaves_seven_days_after_its_newest_change(db, agent, offset, leaves):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")

    report = cleanup.run_cleanup(db, now=newest(entry) + 7 * DAY + offset)

    assert entry.exists() is not leaves
    assert report.removed == ([entry] if leaves else []) and removals(db) == [str(path) for path in report.removed]
    assert [path for path, *_ in report.leaving.get(AGENT, [])] == ([] if leaves else [entry])


@pytest.mark.parametrize("offset, leaves", [(-SECOND, False), (SECOND, True)])
def test_nothing_leaves_in_the_fourteen_days_after_rollout(isolated_db, workspace, agent, offset, leaves):  # noqa: F811
    connection = get_db()
    entry = make_folder(agent / "working" / "draft")
    rollout = newest(entry) + 20 * DAY  # Its own 7 days are long past by the time it may go.
    activate(connection, rollout, everything=True)

    report = cleanup.run_cleanup(connection, now=rollout + 14 * DAY + offset)

    assert entry.exists() is not leaves
    assert report.removed == ([entry] if leaves else [])


@pytest.mark.parametrize("kept_after", [0 * DAY, 10 * DAY])
@pytest.mark.parametrize("offset, leaves", [(-SECOND, False), (SECOND, True)])
def test_a_kept_entry_leaves_ninety_days_after_its_later_change_or_keep(
        db, agent, kept_after, offset, leaves):  # noqa: F811
    entry = make_folder(agent / "working" / "reference")
    changed = newest(entry)
    write_keep(entry, kind="agent", by_id=AGENT, source="manual", db=db, at=(changed + kept_after).isoformat())

    cleanup.run_cleanup(db, now=changed + kept_after + 90 * DAY + offset)

    assert entry.exists() is not leaves


def test_a_file_changed_deep_inside_keeps_the_whole_entry(db, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "project")
    os.utime(entry / "sub" / "result.txt", (SOON.timestamp(), SOON.timestamp()))

    report = cleanup.run_cleanup(db, now=SOON + DAY)

    assert (entry / "top.txt").exists() and report.removed == []


def test_a_file_added_now_with_an_old_modification_time_is_young(db, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "installed")
    old = (STARTED - 90 * DAY).timestamp()
    os.utime(entry / "top.txt", (old, old))

    assert cleanup.run_cleanup(db, now=STARTED + DAY).removed == []


def test_an_entry_too_young_or_kept_is_not_walked(db, agent, monkeypatch):  # noqa: F811
    make_folder(agent / "working" / "young")
    kept = make_folder(agent / "working" / "kept")
    write_keep(kept, kind="agent", by_id=AGENT, source="manual", db=db, at=STARTED.isoformat())

    assert cleanup.run_cleanup(db, now=STARTED + DAY).walked == 0
    assert cleanup.run_cleanup(db, now=SOON).walked == 1  # Only the unkept one.


# --- where it looks ---------------------------------------------------------

def test_every_work_area_is_covered_and_nothing_else(db, workspace):  # noqa: F811
    folders = {}
    for name, state in {"active": "active", "busy": "active", "done": "archived", "gone": "purged"}.items():
        thread = make_thread(db, prefix=name)
        db.execute("UPDATE threads SET lifecycle_state=? WHERE id=?", (state, thread))
        folders[name] = workspace / ".threads" / thread
    db.execute("INSERT INTO active_turns(id, thread_id, execution_epoch, model, status, started_at, boot_epoch) "
               "VALUES ('turn-1', ?, 0, 'native/test', 'running', ?, 'boot')",
               (folders["busy"].name, datetime.now(timezone.utc).isoformat()))
    db.commit()
    leaving = [
        make_folder(folders["active"] / "working" / "draft"), make_folder(folders["active"] / "scratch" / "draft"),
        make_file(folders["active"] / "notes.md"), make_folder(folders["busy"] / "working" / "mid-turn"),
        make_folder(folders["done"] / "working" / "snapshot"), make_folder(folders["gone"] / "working" / "left"),
        make_folder(workspace / ".threads" / "no-row" / "working" / "left"),
        make_folder(workspace / "working" / "shared-draft"),
    ]
    staying = [make_folder(folders["active"] / name) for name in ("context", "skills", "uploads")]
    staying += [make_folder(workspace / "notes"), make_file(workspace / "loose.md")]

    report = cleanup.run_cleanup(db, now=SOON)

    assert sorted(report.removed) == sorted(leaving)
    assert not any(path.exists() for path in leaving) and all(path.exists() for path in staying)
    assert sorted(removals(db)) == sorted(map(str, leaving))  # One record each, none for what was inside.


def test_a_shared_working_folder_has_no_agent_to_tell(db, workspace):  # noqa: F811
    entry = make_folder(workspace / "working" / "shared-draft")

    assert cleanup.run_cleanup(db, now=newest(entry) + 6 * DAY).leaving == {}


# --- what it never removes --------------------------------------------------

@pytest.mark.parametrize("where", ["the entry", "inside the entry", "above the entry"])
def test_a_registered_repository_keeps_the_entry(db, workspace, agent, where):  # noqa: F811
    entry = make_folder(agent / "working" / "code")
    _repository(db, workspace, {"the entry": entry, "inside the entry": entry / "sub" / "repo",
                                "above the entry": agent}[where])

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.stopped is None and report.removed == [] and (entry / "top.txt").exists()


def test_a_folder_registered_as_a_working_copy_keeps_the_entry_it_is_in(db, workspace, agent, tmp_path):  # noqa: F811
    entry = make_folder(agent / "working" / "code")
    repo = _repository(db, workspace, tmp_path / "repo")
    make_file(repo / ".git" / "worktrees" / "copy" / "gitdir", str(entry / "sub" / ".git"))
    other = make_folder(agent / "working" / "other")

    report = cleanup.run_cleanup(db, now=WHEN)

    assert (entry / "top.txt").exists() and report.removed == [other]


@pytest.mark.parametrize("owned", ["the working folder", "the entry", "a file inside"])
def test_what_the_person_owns_keeps_the_entry(db, agent, owned):  # noqa: F811
    entry = make_folder(agent / "working" / "book")
    paths = {"the working folder": entry.parent, "the entry": entry, "a file inside": entry / "sub" / "result.txt"}
    register(db, paths[owned], UI_PRINCIPAL)
    beside = make_folder(agent / "working" / "book2")

    cleanup.run_cleanup(db, now=WHEN)

    assert (entry / "top.txt").exists()
    assert beside.exists() is (owned == "the working folder")


def test_an_attached_file_stays(db, agent):  # noqa: F811
    attached = make_file(agent / "uploads" / "turn" / "photo.png")

    assert cleanup.run_cleanup(db, now=WHEN).removed == [] and attached.exists()


# --- links ------------------------------------------------------------------

@pytest.mark.parametrize("leads_to", ["a folder elsewhere", "nothing", "an entry beside it", "another agent's entry"])
def test_an_entry_that_is_a_link_stays_wherever_it_leads(db, workspace, agent, leads_to):  # noqa: F811
    target = {"a folder elsewhere": workspace / "elsewhere", "nothing": workspace / "gone",
              "an entry beside it": agent / "working" / "beside",
              "another agent's entry": agent.parent / "another-agent" / "working" / "theirs"}[leads_to]
    if leads_to != "nothing":
        make_folder(target)
    link = agent / "working" / "shortcut"
    link.symlink_to(target)

    report = cleanup.run_cleanup(db, now=SOON)

    in_a_work_area = leads_to in ("an entry beside it", "another agent's entry")
    assert link.is_symlink() and report.removed == ([target] if in_a_work_area else [])
    assert not report.unread and not report.refused and not report.kept
    assert all(listed.path != link for entries in report.leaving.values() for listed in entries)


def test_a_link_inside_a_folder_leaves_with_it_and_what_it_names_stays(db, workspace, agent):  # noqa: F811
    target = make_folder(workspace / "elsewhere")
    folder = make_folder(agent / "working" / "results")
    (folder / "shortcut").symlink_to(target, target_is_directory=True)

    assert cleanup.run_cleanup(db, now=SOON).removed == [folder] and not folder.exists()
    assert (target / "top.txt").exists() and (target / "sub" / "result.txt").exists()


def test_a_work_area_that_is_a_link_is_not_one(db, workspace, agent):  # noqa: F811
    outside = make_folder(workspace / "elsewhere")
    (agent / "working").rmdir()
    (agent / "working").symlink_to(outside, target_is_directory=True)

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.removed == [] and (outside / "top.txt").exists()


# --- when it may not run, or cannot read ------------------------------------

def test_nothing_is_removed_until_the_cleanup_is_activated(isolated_db, workspace, agent):  # noqa: F811
    connection = get_db()
    entry = make_folder(agent / "working" / "ancient")

    report = cleanup.run_cleanup(connection, now=STARTED + 4000 * DAY)

    assert report.stopped == NOT_ACTIVATED and entry.exists() and removals(connection) == []
    assert connection.execute("SELECT 1 FROM settings WHERE key=?", (STATE_KEY,)).fetchone() is None


def test_activating_twice_never_moves_the_rollout_date(isolated_db, workspace):  # noqa: F811
    connection = get_db()
    first = activate(connection, SOON, everything=True)

    assert activate(connection, SOON + 5 * DAY, everything=True) == first == SOON.isoformat()


def test_a_run_needs_a_clean_connection(db):  # noqa: F811
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES ('open','1','t')")
    with pytest.raises(TransactionOwnershipError):
        cleanup.run_cleanup(db, now=WHEN)
    db.rollback()


def test_registrations_that_cannot_be_read_stop_the_run(db, workspace, agent):  # noqa: F811
    entry = make_folder(agent / "working" / "old")
    _repository(db, workspace, workspace / "repo")
    db.execute("UPDATE project_repo_policies SET repo_name='.hidden'")
    db.commit()

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.stopped == INVENTORY and report.removed == [] and entry.exists()


def test_a_missing_repository_holds_only_linked_working_copies(db, workspace, agent):  # noqa: F811
    old, copy = make_folder(agent / "working" / "old"), make_folder(agent / "working" / "copy")
    make_file(copy / "sub" / ".git", "gitdir: /gone/repo/.git/worktrees/copy")
    (_repository(db, workspace, workspace / "repo") / ".git").rmdir()

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.stopped is None and report.removed == [old]
    assert (copy / "top.txt").exists() and report.unread == []


def test_a_night_that_only_holds_linked_copies_says_why(db, workspace, agent, caplog):  # noqa: F811
    """Nothing else is due, so the shared Keep answer is never asked."""
    copy = make_folder(agent / "working" / "copy")
    make_file(copy / "sub" / ".git", "gitdir: /gone/repo/.git/worktrees/copy")
    repo = _repository(db, workspace, workspace / "repo")
    (repo / ".git").rmdir()

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.removed == [] and (copy / "top.txt").exists()
    (line,) = [line for line in caplog.messages if "linked working copy" in line]
    assert str(repo) in line


def test_a_copy_cleanup_will_leave_alone_is_never_announced_as_leaving(db, workspace, agent):  # noqa: F811
    old, copy = make_folder(agent / "working" / "old"), make_folder(agent / "working" / "copy")
    make_file(copy / "sub" / ".git", "gitdir: /gone/repo/.git/worktrees/copy")
    (_repository(db, workspace, workspace / "repo") / ".git").rmdir()

    report = cleanup.run_cleanup(db, now=newest(old) + 7 * DAY - SECOND)

    assert [path for path, *_ in report.leaving[AGENT]] == [old]


@pytest.mark.parametrize("locked", ["a folder inside an entry", "an agent's folder"])
def test_what_cannot_be_read_is_reported_as_unread_and_the_rest_still_goes(db, workspace, agent, locked):  # noqa: F811
    entry = make_folder(agent / "working" / "locked")
    other = make_folder(workspace / ".threads" / "another-agent" / "working" / "old")
    folder = entry / "sub" if locked == "a folder inside an entry" else agent
    folder.chmod(0)
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    try:
        report = cleanup.run_cleanup(db, now=WHEN)
    finally:
        logger.remove(sink)
        folder.chmod(0o755)

    assert (entry / "sub" / "result.txt").exists()
    assert report.removed == [other] and report.refused == [] and report.held == []
    if folder is agent:  # Nobody could look: its own folder and the work folders in it.
        assert set(report.unread) <= {agent, agent / "working", agent / "scratch"} and agent in report.unread
    else:
        assert report.unread == [entry]
    ours = [line for line in lines if "file cleanup" in line]
    assert ours and not any(str(workspace) in line or "locked" in line or AGENT in line for line in ours)


def test_a_keep_marker_that_cannot_be_read_keeps_the_entry(db, agent, monkeypatch):  # noqa: F811
    entry = make_folder(agent / "working" / "marked")
    marker = make_file(entry / keep_walk._MARKER)
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path).endswith(marker.name):
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)

    report = cleanup.run_cleanup(db, now=WHEN)

    monkeypatch.undo()
    assert report.unread == [entry] and report.removed == [] and marker.exists()


def test_a_long_name_and_a_deep_folder_leave_like_any_other(db, agent):  # noqa: F811
    long = make_file(agent / "working" / ("n" * 251 + ".txt"))
    deep = agent / "working" / "deep"
    make_file(deep.joinpath(*["d"] * 60) / "end.txt")

    report = cleanup.run_cleanup(db, now=SOON)

    assert sorted(report.removed) == sorted([long, deep]) and holding_folders(agent) == []
