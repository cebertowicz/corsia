"""A project with no folder holds no files, so it must not stop the Keep reader.

The startup conversion leaves a project with no stored path and no folder as it is
(``core/project_path_conversion.py``), so such a row is ordinary on an install that
has been in use for a while. Anything else that does not resolve still stops every
removal, because files may be there that the reader cannot place.
"""

from __future__ import annotations

import json
from pathlib import Path

from loguru import logger
import pytest

from core.thread_lifecycle import run_retention_sweep
from registry.keep_areas import WorkAreas
from tests.test_deleters_honor_keep import DAY, _now
from tests.test_keep_file_tool import (  # noqa: F401  (fixtures and helpers)
    _file,
    _keep,
    _project,
    _thread,
    db,
    on_the_test_connection,
    workspace,
)


def _row(db, name: str, path: str | None) -> None:
    db.execute(
        "INSERT INTO projects (id, name, path, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'archived', 't', 't')",
        (name.lower(), name, path),
    )
    db.commit()


@pytest.mark.parametrize("stored", [None, ""])
async def test_an_agent_can_keep_a_file_beside_a_folderless_project(
    db, workspace, on_the_test_connection, stored
):
    _row(db, "Old Idea", stored)
    caller = _thread(db, "caller")
    path = _file(workspace, caller)

    result = json.loads(await _keep(path, caller, workspace))

    assert result["entry"] == str(path)


async def test_the_sweep_still_works_beside_a_folderless_project(
    db, workspace, on_the_test_connection
):
    _row(db, "Old Idea", None)
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/kept/a.md")
    stale = _file(workspace, owner, "working/stale/a.md")
    await _keep(kept, owner, workspace)
    db.commit()
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    try:
        run_retention_sweep(db, now=_now() + 8 * DAY, workspace=workspace)
    finally:
        logger.remove(sink)

    assert kept.exists()
    assert not stale.parent.exists()
    # The log names what went, and only that.
    assert [line for line in lines if line.startswith("working trim removed")] == [
        f"working trim removed {stale.parent}"
    ]


def test_the_other_projects_are_still_read(db, workspace):
    folder = _project(db, workspace, "garden")
    _row(db, "Old Idea", None)

    areas = WorkAreas(db, workspace=workspace)

    assert areas.valid
    assert areas.scopes == [workspace.resolve(), folder.resolve()]


@pytest.mark.parametrize("stored", ["/nowhere/projects/old-idea", "workspace://other/projects/old-idea"])
def test_a_stored_folder_that_does_not_resolve_still_stops_removals(db, workspace, stored):
    _row(db, "Old Idea", stored)

    assert not WorkAreas(db, workspace=workspace).valid


def test_a_link_in_the_folders_place_still_stops_removals(db, workspace):
    target = workspace / "working" / "old-idea"
    target.mkdir(parents=True)
    (workspace / "projects").mkdir()
    (workspace / "projects" / "old-idea").symlink_to(target, target_is_directory=True)
    _row(db, "Old Idea", None)

    assert not WorkAreas(db, workspace=workspace).valid


def test_a_file_in_the_folders_place_still_stops_removals(db, workspace):
    (workspace / "projects").mkdir()
    (workspace / "projects" / "old-idea").write_text("not a folder")
    _row(db, "Old Idea", None)

    assert not WorkAreas(db, workspace=workspace).valid


def test_a_place_that_cannot_be_read_still_stops_removals(db, workspace, monkeypatch):
    _row(db, "Old Idea", None)
    place = workspace.resolve() / "projects" / "old-idea"
    lstat = Path.lstat

    def refused(path):
        if path == place:
            raise PermissionError(13, "Permission denied", str(path))
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", refused)

    areas = WorkAreas(db, workspace=workspace)

    assert not areas.valid
    assert isinstance(areas.error, PermissionError)
