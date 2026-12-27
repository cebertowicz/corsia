"""A registered repository that can't list its working copies stops nothing but the removal of linked copies.

A registration outlives its folder, so one that names a deleted checkout, or one on a disk that
isn't connected, is ordinary. Each case registers real rows and drives the real tool or sweep.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from core.thread_lifecycle_keep import NOT_KEPT, PROTECTED, keep_verdicts
from core.workspace_top_entries import undeclared_top_entries
from registry.keep_areas import WorkAreas
from tests.test_deleters_honor_keep import DAY, _now, _purged, _root, _sweep
from tests.test_keep_file_tool import (  # noqa: F401  (fixtures and helpers)
    _file,
    _keep,
    _project,
    _thread,
    db,
    on_the_test_connection,
    workspace,
)


def _register(db, workspace: Path, name: str, repo: Path) -> Path:  # noqa: F811
    _project(db, workspace, name)
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES (?,'repo',?)",
               (name, str(repo)))
    db.commit()
    return repo


def _record(repo: Path, name: str, text: str) -> None:
    """One of the records Git keeps of a repository's linked working copies."""
    folder = repo / ".git" / "worktrees" / name
    folder.mkdir(parents=True)
    (folder / "gitdir").write_text(text)


def _linked(copy: Path) -> Path:
    """Make ``copy`` a linked working copy of a repository that isn't there; returns a file in it."""
    copy.mkdir(parents=True, exist_ok=True)
    (copy / ".git").write_text("gitdir: /gone/repo/.git/worktrees/copy\n")
    source = copy / "main.py"
    source.write_text("work in progress")
    return source


def _missing(repo: Path) -> None:
    """The checkout was deleted, or its disk isn't connected."""


def _git_is_a_file(repo: Path) -> None:
    repo.mkdir(parents=True)
    (repo / ".git").write_text("gitdir: /elsewhere/.git/worktrees/repo\n")


def _broken_record(repo: Path) -> None:
    (repo / ".git" / "worktrees" / "broken").mkdir(parents=True)


def _relative_record(repo: Path) -> None:
    _record(repo, "relative", "../../copy/.git")


UNLISTED = [_missing, _git_is_a_file, _broken_record, _relative_record]


@pytest.fixture(params=UNLISTED, ids=lambda make: make.__name__.strip("_"))
def unlisted(request, db, workspace, tmp_path) -> Path:  # noqa: F811
    repo = _register(db, workspace, "garden", tmp_path / "repo")
    request.param(repo)
    return repo


async def test_an_agent_can_keep_a_file(db, workspace, on_the_test_connection, unlisted):  # noqa: F811
    caller = _thread(db, "caller")
    path = _file(workspace, caller)

    assert json.loads(await _keep(path, caller, workspace))["entry"] == str(path)


async def test_the_sweep_removes_the_rest_and_leaves_linked_copies(
    db, workspace, on_the_test_connection, unlisted  # noqa: F811
):
    owner = _thread(db, "owner")
    working = _root(workspace, owner) / "working"
    kept = _file(workspace, owner, "working/kept/a.md")
    stale = _file(workspace, owner, "working/stale/a.md")
    clone = _file(workspace, owner, "working/clone/.git/HEAD")
    empty = _file(workspace, owner, "working/cache/.git")
    empty.write_text("")
    itself, inside = _linked(working / "copy"), _linked(working / "task" / "copy")
    await _keep(kept, owner, workspace)

    report = _sweep(db, workspace)

    assert kept.exists() and itself.exists() and inside.exists()
    assert not stale.parent.exists() and not clone.parents[1].exists() and not empty.parent.exists()
    assert (report.working_files_trimmed, report.working_trim_errors) == (3, 0)


async def test_a_purged_folder_that_is_a_linked_copy_stays_whole(
    db, workspace, on_the_test_connection, unlisted  # noqa: F811
):
    owner = _thread(db, "owner")
    _worker, root, loose = _purged(db, workspace, owner, _now())
    source = _linked(root)

    report = _sweep(db, workspace, days=0)

    assert source.exists() and loose.exists() and (root / ".git").exists()
    assert report.purge_cleanup_errors == 0


async def test_a_purged_folder_loses_everything_but_its_linked_copy(
    db, workspace, on_the_test_connection, unlisted  # noqa: F811
):
    owner = _thread(db, "owner")
    _worker, root, loose = _purged(db, workspace, owner, _now())
    source = _linked(root / "checkout")

    _sweep(db, workspace, days=0)

    assert source.exists() and not loose.exists()


def test_the_copies_a_repository_did_list_stay_protected_beside_a_bad_record(
    db, workspace, tmp_path  # noqa: F811
):
    """By Git's list alone: this copy has lost the file at its top."""
    repo = _register(db, workspace, "garden", tmp_path / "repo")
    owner = _thread(db, "owner")
    listed = _file(workspace, owner, "working/listed/main.py").parent
    _broken_record(repo)
    _record(repo, "listed", str(listed / ".git"))

    assert keep_verdicts(db, workspace, _now() + 8 * DAY, [listed]) == {listed: PROTECTED}


@pytest.mark.parametrize("leads_to", [".", "sub", "main.py"])
def test_a_link_into_a_copy_gets_the_same_answer_as_when_the_copy_was_listed(
    db, workspace, tmp_path, leads_to  # noqa: F811
):
    repo = _register(db, workspace, "garden", tmp_path / "repo")
    copy = _linked(tmp_path / "elsewhere" / "copy").parent
    (copy / "sub").mkdir()
    _record(repo, "copy", str(copy / ".git"))
    link = _file(workspace, _thread(db, "owner"), "working/other/a.md").parents[1] / "link"
    link.symlink_to(copy / leads_to)
    later = _now() + 8 * DAY
    assert keep_verdicts(db, workspace, later, [link]) == {link: PROTECTED}

    shutil.rmtree(repo)

    assert keep_verdicts(db, workspace, later, [link]) == {link: PROTECTED}


def test_the_top_folder_check_names_no_linked_copy_as_undeclared(db, workspace, unlisted):  # noqa: F811
    _linked(workspace / "copy")
    _linked(workspace / "holder" / "copy")
    (workspace / "link").symlink_to(workspace / "copy")
    (workspace / "stray.txt").write_text("nobody declared this")

    undeclared = undeclared_top_entries(db)

    assert "stray.txt" in undeclared and undeclared.isdisjoint({"copy", "holder", "link"})


def test_a_top_folder_entry_that_cannot_be_read_is_still_named(db, workspace, tmp_path):  # noqa: F811
    _register(db, workspace, "garden", tmp_path / "repo")
    locked = workspace / "locked"
    locked.mkdir()
    (workspace / "stray.txt").write_text("nobody declared this")
    locked.chmod(0)
    try:
        assert {"locked", "stray.txt"} <= undeclared_top_entries(db)
    finally:
        locked.chmod(0o700)


def test_linked_copies_leave_again_once_every_repository_can_be_read(db, workspace, tmp_path):  # noqa: F811
    """A copy no registered repository lists isn't protected, as before."""
    repo = _register(db, workspace, "garden", tmp_path / "repo")
    copy = _linked(_root(workspace, _thread(db, "owner")) / "working" / "copy").parent
    later = _now() + 8 * DAY
    assert keep_verdicts(db, workspace, later, [copy]) == {copy: PROTECTED}

    (repo / ".git").mkdir(parents=True)

    assert keep_verdicts(db, workspace, later, [copy]) == {copy: NOT_KEPT}


def test_one_warning_names_every_repository_that_could_not_be_listed(db, workspace, tmp_path, caplog):  # noqa: F811
    repos = [_register(db, workspace, name, tmp_path / name) for name in ("garden", "orchard")]
    owner = _thread(db, "owner")
    entries = [_file(workspace, owner, f"working/{name}/a.md").parent for name in ("one", "two")]

    keep_verdicts(db, workspace, _now() + 8 * DAY, entries)

    (line,) = [line for line in caplog.messages if "linked working copy" in line]
    assert all(str(repo) in line for repo in repos)


def test_the_top_folder_check_says_which_repository_could_not_be_listed(db, workspace, tmp_path, caplog):  # noqa: F811
    repo = _register(db, workspace, "garden", tmp_path / "repo")
    _linked(workspace / "copy")

    undeclared_top_entries(db)

    (line,) = [line for line in caplog.messages if "linked working copy" in line]
    assert str(repo) in line


def test_a_repository_that_is_gone_still_protects_its_own_place(db, workspace):  # noqa: F811
    owner = _thread(db, "owner")
    entry = _root(workspace, owner) / "working" / "clones"
    repo = _register(db, workspace, "garden", entry / "repo")
    repo.mkdir(parents=True)
    (repo / "notes.md").write_text("work")
    beside = _file(workspace, owner, "working/other/a.md").parent

    assert WorkAreas(db, workspace=workspace).valid
    assert keep_verdicts(db, workspace, _now() + 8 * DAY, [entry, beside]) == {entry: PROTECTED, beside: NOT_KEPT}
    shutil.rmtree(repo)
    assert keep_verdicts(db, workspace, _now() + 8 * DAY, [entry, beside]) == {entry: PROTECTED, beside: NOT_KEPT}
