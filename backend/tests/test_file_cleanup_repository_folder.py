"""A work folder that is itself the top of a Git repository: everything in it stays, as one unit.

Real repositories, made by Git itself, and the real nightly job or one real run of the cleanup.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from core import file_cleanup as cleanup, file_cleanup_judge as judge
from core.thread_lifecycle_workers import archive_settled_worker
from jobs import file_cleanup_run as run
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    DAY, MOMENTS, SOON, STARTED, agent, at, db, holding_folders, make_file, real_listings, removals, workspace,
)
from tests.test_file_cleanup_finished_helpers import begun, helpers_file  # noqa: F401  (fixture)
from tests.test_file_cleanup_first_wait import HELPER, STARTER, add, nights
from tests.test_file_cleanup_health import records
from tests.test_file_cleanup_start import fresh  # noqa: F401  (fixture)

#: An agent's own folder and the work folders in it, below ``.threads/<id>``.
PLACES = {"scratch": "scratch", "working": "working", "the agent's own folder": "."}


def git(*args: str | Path) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=/dev/null", *map(str, args)], check=True, capture_output=True, timeout=30,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})


@pytest.fixture
def source(tmp_path) -> Path:
    """A repository with one commit, outside the workspace and registered nowhere."""
    repo = tmp_path / "source"
    git("init", "-q", repo)
    make_file(repo / "main.py")
    make_file(repo / "docs" / "guide.md")
    git("-C", repo, "add", ".")
    git("-C", repo, "commit", "-qm", "first")
    return repo


KINDS = {
    "a full clone": lambda source, folder: git("clone", "-q", source, folder),
    "a linked copy": lambda source, folder: git("-C", source, "worktree", "add", "-q", "--detach", folder),
    "a bare clone": lambda source, folder: git("clone", "-q", "--bare", source, folder),
}


def contents(folder: Path) -> list[Path]:
    return sorted(folder.rglob("*"))


# --- the nightly job --------------------------------------------------------------


@pytest.mark.usefixtures("real_listings")
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("kind", KINDS)
def test_nothing_in_it_leaves_and_nobody_is_warned(fresh, workspace, begun, source, kind, place):  # noqa: F811
    helper = workspace / ".threads" / HELPER
    folder = helper / PLACES[place]
    folder.parent.mkdir(parents=True, exist_ok=True)
    KINDS[kind](source, folder)
    unsaved = [make_file(folder / "unsaved.md"), make_file(folder / "notes" / "draft.md")]
    if folder == helper:
        unsaved += [make_file(folder / name / "draft.md") for name in ("scratch", "working")]
    held = [path for path in folder.iterdir() if folder != helper or path.name not in ("scratch", "working")]
    before = contents(folder)
    add(fresh, "other")
    assert archive_settled_worker(fresh, "other")
    fresh.commit()
    plain = make_file(workspace / ".threads" / "other" / "scratch" / "old.md")
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 8)

    assert left == {7: [str(plain)]} and set(told) == {(5, STARTER), (6, STARTER)}  # The cleanup was running.
    assert all(str(helper) not in note for note in told.values())
    assert contents(folder) == before and all(path.read_text() == "work" for path in unsaved)
    assert records(fresh)[-1]["repository_held"] == len(held) + (2 if folder == helper else 0)


@pytest.mark.usefixtures("real_listings")
def test_files_still_leave_in_a_workspace_that_is_a_repository(fresh, workspace, begun):  # noqa: F811
    """Every workspace is one: its own history is kept with Git."""
    git("init", "-q", workspace)
    git("init", "-q", workspace / ".threads")
    files = [helpers_file(workspace), *(make_file(workspace / ".threads" / HELPER / place)
                                        for place in ("top.md", "working/old.md"))]
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 8)

    assert set(told) == {(5, STARTER), (6, STARTER)}
    assert {night: set(paths) for night, paths in left.items()} == {7: {str(path) for path in files}}
    assert not any(path.exists() for path in files) and records(fresh)[-1]["repository_held"] == 0


# --- one run ------------------------------------------------------------------------


def test_the_shared_working_folder_counts_and_the_workspace_around_it_does_not(db, workspace, source):  # noqa: F811
    git("init", "-q", workspace)
    shared = workspace / "working"
    first = make_file(shared / "old.md")
    assert cleanup.run_cleanup(db, now=SOON).removed == [first]

    shared.rmdir()
    git("clone", "-q", source, shared)
    second = make_file(shared / "unsaved.md")
    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [] and second.exists() and removals(db) == [str(first)]
    assert report.repository_held == len(list(shared.iterdir()))


def test_a_repository_in_one_work_folder_holds_nothing_beside_that_folder(db, agent, source):  # noqa: F811
    (agent / "scratch").mkdir()
    git("clone", "-q", source, agent / "scratch")
    beside = [make_file(agent / "top.md"), make_file(agent / "working" / "old.md")]

    report = cleanup.run_cleanup(db, now=SOON)

    assert sorted(report.removed) == sorted(beside) and (agent / "scratch" / "main.py").exists()


@pytest.mark.parametrize("mark", ["a folder in other capitals", "a link", "a file"])
def test_any_item_with_gits_name_marks_the_folder(db, agent, tmp_path, mark):  # noqa: F811
    work = agent / "working"
    if mark == "a link":
        (work / ".git").symlink_to(tmp_path / "gone")
    elif mark == "a file":
        make_file(work / ".git", "gitdir: /gone")
    else:
        (work / ".GIT").mkdir()
    entry = make_file(work / "draft.md")

    report = cleanup.run_cleanup(db, now=STARTED + 6 * DAY)
    assert report.repository_held == 0 and report.leaving == {}  # Not due by age yet, and no warning is written.
    report = cleanup.run_cleanup(db, now=SOON)

    assert entry.exists() and report.removed == []
    assert report.repository_held == (1 if mark == "a link" else 2)  # A link is never an entry the cleanup judges.


# --- a repository made while the night is going ----------------------------------------


@pytest.mark.parametrize("moment", [moment for moment in MOMENTS if moment != "as the lock is taken"])
@pytest.mark.parametrize("place", PLACES)
def test_one_made_after_an_entry_was_judged_keeps_it(db, agent, at, place, moment):  # noqa: F811
    folder = agent / PLACES[place]
    entry = make_file((agent / "scratch" if folder == agent else folder) / "draft.md")
    ran = at(moment, lambda: git("init", "-q", folder))

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and entry.read_text() == "work" and report.removed == [] and removals(db) == []
    assert report.repository_held == 1 and report.refused == report.unread == report.held == []
    assert holding_folders(agent) == []


def test_a_bare_one_completed_around_an_entry_already_moved_aside_keeps_it(db, agent, at):  # noqa: F811
    head = make_file(agent / "working" / "HEAD")

    def complete() -> None:
        for name in ("objects", "refs"):
            (agent / "working" / name).mkdir()

    ran = at("after the move", complete)
    report = cleanup.run_cleanup(db, now=SOON)
    assert ran and head.exists() and report.removed == [] and report.repository_held == 1


# --- a folder that can't be read ---------------------------------------------------------


def test_nothing_leaves_a_work_folder_when_the_agents_own_cannot_be_looked_into(db, agent, monkeypatch):  # noqa: F811
    entry, own = make_file(agent / "scratch" / "draft.md"), make_file(agent / "top.md")
    real = judge.in_repository

    def look(folder, *args):
        if folder.path == entry.parent:
            raise PermissionError(13, "Permission denied")
        return real(folder, *args)

    monkeypatch.setattr(judge, "in_repository", look)
    report = cleanup.run_cleanup(db, now=SOON)
    assert entry.exists() and report.unread == [entry.parent] and report.removed == [own]


def test_an_entry_goes_back_when_the_look_before_its_removal_fails(db, agent, at):  # noqa: F811
    entry = make_file(agent / "scratch" / "draft.md")
    ran = at("after the last walk", lambda: agent.chmod(0o300))
    try:
        report = cleanup.run_cleanup(db, now=SOON)
    finally:
        agent.chmod(0o755)
    assert ran and entry.read_text() == "work" and removals(db) == [] and holding_folders(agent) == []
    assert report.unread == [entry] and report.put_back == [entry] and report.repository_held == 0
