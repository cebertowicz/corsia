"""Whose files the Keep call reaches: the caller's own, a direct worker's in its
own scope, and no one else's.

The fixtures and helpers are imported from ``test_keep_file_tool``, which holds the
tool's own behaviour, so nothing here re-decides a check or repeats a fixture.
"""

from __future__ import annotations

import json

from tests.test_keep_file_tool import (
    _file,
    _keep,
    _marks,
    _project,
    _thread,
    db,
    on_the_test_connection,
    workspace,
)


async def test_a_project_agents_own_file_is_kept(db, workspace, on_the_test_connection):
    """A project agent's own file, named relative to the folder it works in.

    Round 1 built the work areas from the tool's workspace, which for a project
    agent is the project folder and has no work areas of its own, so this file was
    refused as not an entry.
    """
    folder = _project(db, workspace, "alpha")
    caller = _thread(db, "caller", project="alpha")
    path = _file(folder, caller, "notes/one.md")

    result = json.loads(await _keep(path.relative_to(folder), caller, folder))

    assert result["entry"] == str(folder / ".threads" / caller / "notes")
    assert result["entry_kind"] == "folder"
    (mark,) = _marks(db)
    assert mark["path"] == str(path.resolve())


async def test_a_project_agents_own_file_is_kept_on_an_absolute_path(db, workspace, on_the_test_connection):
    folder = _project(db, workspace, "alpha")
    caller = _thread(db, "caller", project="alpha")
    path = _file(folder, caller, "notes/one.md")

    result = json.loads(await _keep(path, caller, folder))

    assert result["entry"] == str(folder / ".threads" / caller / "notes")
    assert result["leave_date"]


async def test_a_parent_keeps_its_workers_file_before_and_after_archive(
    db, workspace, on_the_test_connection,
):
    """FK2 holds for a project worker, while it is active and once it is archived."""
    from core.thread_lifecycle_workers import archive_settled_worker

    folder = _project(db, workspace, "alpha")
    caller = _thread(db, "caller", project="alpha")
    worker = _thread(db, "worker", parent=caller, project="alpha")
    path = _file(folder, worker, "scratch/notes.md")

    before = json.loads(await _keep(path, caller, folder))
    assert archive_settled_worker(db, worker)
    after = json.loads(await _keep(path, caller, folder))

    assert before["entry"] == after["entry"] == str(folder / ".threads" / worker / "scratch")
    assert len(_marks(db)) == 1


async def test_a_workers_file_under_another_projects_folder_is_refused(
    db, workspace, on_the_test_connection,
):
    """A parent link across projects is not a worker of this caller."""
    caller = _thread(db, "caller")
    other = _project(db, workspace, "beta")
    worker = _thread(db, "worker", parent=caller, project="beta")
    path = _file(other, worker)

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


async def test_a_workers_id_under_another_projects_folder_is_refused(
    db, workspace, on_the_test_connection,
):
    """The same worker id in this caller's scope says nothing about another project's folder."""
    caller = _thread(db, "caller")
    _project(db, workspace, "alpha")
    _project(db, workspace, "beta")
    worker = _thread(db, "worker", parent=caller, project="alpha")
    elsewhere = _file(workspace / "projects" / "beta", worker)

    from tools.keep_file import NOT_YOURS

    result = await _keep(elsewhere, caller, workspace)

    assert result == NOT_YOURS.format(path=str(elsewhere))
    assert _marks(db) == []

async def test_a_strangers_file_is_refused_and_nothing_is_written(db, workspace, on_the_test_connection):
    caller = _thread(db, "caller")
    stranger = _thread(db, "stranger")
    path = _file(workspace, stranger)

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


async def test_a_sibling_workers_file_is_refused_and_nothing_is_written(
    db, workspace, on_the_test_connection,
):
    """A worker in the same project is not the caller's: only its own parent keeps it."""
    parent = _thread(db, "parent")
    caller = _thread(db, "caller", parent=parent)
    sibling = _thread(db, "sibling", parent=parent)
    path = _file(workspace, sibling, "scratch/notes.md")

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


async def test_a_grandchild_workers_file_is_refused(db, workspace, on_the_test_connection):
    """Only a direct child's folder passes; a worker's own worker is one step too far."""
    caller = _thread(db, "caller")
    worker = _thread(db, "worker", parent=caller)
    grandchild = _thread(db, "grandchild", parent=worker)
    path = _file(workspace, grandchild, "scratch/notes.md")

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


async def test_an_unreadable_work_area_says_so_rather_than_denying(
    db, workspace, on_the_test_connection,
):
    """A work area the inventory cannot read is unknown, not "Keep does not apply"."""
    caller = _thread(db, "caller")
    path = _file(workspace, caller)
    db.execute(
        "INSERT INTO projects (id, name, path, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'active', 't', 't')",
        ("broken", "Broken", "/nowhere/projects/broken"),
    )
    db.commit()

    from tools.keep_file import INVENTORY_UNAVAILABLE

    result = await _keep(path, caller, workspace)

    assert result == INVENTORY_UNAVAILABLE.format(path=str(path))
    assert _marks(db) == []

