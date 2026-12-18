"""An agent's Keep call: what it keeps, whose files it may keep, and what it refuses.

Every check here is the caller's: the tool adds no permission of its own, so the
tests build the caller, the files and the folder relationships, and read the answer
back through the same reader the Files list uses.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from infra.database import get_db
from registry.keep_areas import WorkAreas
from registry.keep_state import keep_state, leave_date
from tests.registry_helpers import make_session

# ``tools.keep_file`` is imported inside each test, not here: on dev, where the
# tool does not exist, every test then fails by its own name instead of the whole
# file failing to collect.


@pytest.fixture
def db(isolated_db):
    return get_db()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A workspace the ordinary write boundary admits, and nothing else."""
    import uuid

    from infra import config
    from infra.platform_paths import WorkspaceSelection
    from tools import sandbox_config

    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", root)
    # The selection the process carries, so a path resolves against this root the
    # way it resolves against the real one: outside a test the two always agree.
    monkeypatch.setattr(
        config, "WORKSPACE_SELECTION",
        WorkspaceSelection(workspace_id=str(uuid.uuid4()), root=root, name="test"),
    )
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [root])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    monkeypatch.setattr(sandbox_config, "_list_authoritative_repo_policies", lambda **_kw: [])
    return root


@pytest.fixture
def on_the_test_connection(monkeypatch):
    """Run the tool's database job here, on this test's own connection."""
    import infra.db_async as db_async

    async def immediate(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(db_async, "run_in_db", immediate)


def _thread(db, prefix: str, *, parent: str | None = None, project: str | None = None) -> str:
    """A thread row, optionally a child of another thread in a project."""
    thread_id = make_session(db, prefix=prefix)
    if parent is not None:
        db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (parent, thread_id))
    if project is not None:
        db.execute("UPDATE threads SET project_id=? WHERE id=?", (project, thread_id))
    db.commit()
    return thread_id


def _file(root: Path, thread_id: str, relative: str = "loose.md") -> Path:
    path = root / ".threads" / thread_id / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("work")
    return path


def _project(db, workspace: Path, name: str) -> Path:
    """A project record the work areas resolve, and the folder it names."""
    from infra.workspace_paths import workspace_selection_for_root

    folder = workspace / "projects" / name
    folder.mkdir(parents=True, exist_ok=True)
    selection = workspace_selection_for_root(workspace)
    db.execute(
        "INSERT INTO projects (id, name, path, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'active', 't', 't')",
        (name, name.title(), f"workspace://{selection.workspace_id}/projects/{name}"),
    )
    db.commit()
    return folder


def _marks(db) -> list[tuple]:
    return db.execute(
        "SELECT path,kept_by_kind,kept_by_id,source FROM file_keeps"
    ).fetchall()


async def _keep(path: Path, caller: str, workspace: Path) -> str:
    from tools.keep_file import KeepFileTool

    return await KeepFileTool(workspace=workspace).execute(str(path), _thread_id=caller)


async def test_an_agent_keeps_its_own_file(db, workspace, on_the_test_connection):
    caller = _thread(db, "caller")
    path = _file(workspace, caller)

    result = json.loads(await _keep(path, caller, workspace))

    assert result["path"] == str(path)
    assert result["entry"] == str(path)
    assert result["entry_kind"] == "file"
    (mark,) = _marks(db)
    assert (mark["path"], mark["kept_by_kind"], mark["kept_by_id"], mark["source"]) == (
        str(path.resolve()), "agent", caller, "manual",
    )


async def test_an_agent_keeps_an_entry_directly_under_working(db, workspace, on_the_test_connection):
    """A file directly under ``working/`` is one entry of its own, kept on its own.

    The caller is this scope's agent, the thread that may write there: Keep applies
    the same write authority a file write does, so a caller that could not write
    this file cannot keep it either (the next test is that caller).
    """
    from infra.corsia_agent import set_corsia_agent

    caller = _thread(db, "caller")
    set_corsia_agent(caller, db=db)
    shared = workspace / "working"
    shared.mkdir()
    path = shared / "report.md"
    path.write_text("shared work")

    result = json.loads(await _keep(path, caller, workspace))

    assert result["entry"] == str(path)
    assert result["entry_kind"] == "file"
    (mark,) = _marks(db)
    assert mark["kept_by_id"] == caller


async def test_a_parent_keeps_its_workers_file(db, workspace, on_the_test_connection):
    caller = _thread(db, "parent")
    worker = _thread(db, "worker", parent=caller)
    path = _file(workspace, worker, "scratch/notes.md")

    result = json.loads(await _keep(path, caller, workspace))

    entry = workspace / ".threads" / worker / "scratch"
    assert result["entry"] == str(entry)
    assert result["entry_kind"] == "folder"
    (mark,) = _marks(db)
    assert mark["path"] == str(path.resolve())


async def test_a_strangers_file_is_refused_and_nothing_is_written(db, workspace, on_the_test_connection):
    caller = _thread(db, "caller")
    stranger = _thread(db, "stranger")
    path = _file(workspace, stranger)

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


async def test_a_missing_path_is_refused(db, workspace, on_the_test_connection):
    caller = _thread(db, "caller")
    missing = workspace / ".threads" / caller / "scratch" / "gone.md"

    from tools.keep_file import MISSING

    result = await _keep(missing, caller, workspace)

    assert result == MISSING.format(path=str(missing))
    assert _marks(db) == []


async def test_keep_state_reads_the_entry_as_kept_on_the_date_the_tool_returned(
    db, workspace, on_the_test_connection,
):
    caller = _thread(db, "caller")
    path = _file(workspace, caller, "scratch/notes.md")

    result = json.loads(await _keep(path, caller, workspace))

    entry = Path(result["entry"])
    now = datetime.now(timezone.utc)
    state = keep_state(entry, db, now, areas=WorkAreas(db, workspace=workspace))
    assert state is not None and state["kept"] and state["source"] == "manual"
    assert leave_date(state, db, now)[0].isoformat() == result["leave_date"]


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


async def test_a_path_cleanup_never_reaches_is_refused(db, workspace, on_the_test_connection):
    caller = _thread(db, "caller")
    outside = workspace / "notes.md"
    outside.write_text("not in a work area")

    from tools.keep_file import NOT_AN_ENTRY

    result = await _keep(outside, caller, workspace)

    assert result == NOT_AN_ENTRY.format(path=str(outside))
    assert _marks(db) == []


async def test_a_path_with_no_rollout_date_is_refused_and_nothing_is_written(
    db, workspace, on_the_test_connection,
):
    """Without the rollout date the tool cannot say when the entry leaves, so it refuses."""
    caller = _thread(db, "caller")
    path = _file(workspace, caller)
    db.execute("DELETE FROM file_cleanup_rollout")
    db.commit()

    from tools.keep_file import NO_ROLLOUT

    result = await _keep(path, caller, workspace)

    assert result == NO_ROLLOUT
    assert _marks(db) == []


async def test_a_path_the_write_boundary_refuses_is_refused_and_nothing_is_written(
    db, workspace, on_the_test_connection, monkeypatch,
):
    """The caller's own write boundary decides: a path it refuses, this refuses too."""
    from tools import sandbox_config

    caller = _thread(db, "caller")
    # Write access narrowed to the caller's own folder, so a shared working/ file
    # is outside it. The boundary itself is untouched and still makes the call.
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace / ".threads" / caller])
    shared = workspace / "working"
    shared.mkdir()
    path = shared / "report.md"
    path.write_text("shared work")

    result = await _keep(path, caller, workspace)

    assert result.startswith("Error:")
    assert f"Path {path} is outside the sandbox." in result
    assert _marks(db) == []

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


async def test_an_unreadable_work_area_says_so_rather_than_denying(
    db, workspace, on_the_test_connection,
):
    """A work area the inventory cannot read is unknown, not "Keep does not apply"."""
    caller = _thread(db, "caller")
    path = _file(workspace, caller)
    db.execute(
        "INSERT INTO projects (id, name, path, status, created_at, updated_at)"
        " VALUES (?, ?, NULL, 'active', 't', 't')",
        ("broken", "Broken"),
    )
    db.commit()

    from tools.keep_file import INVENTORY_UNAVAILABLE

    result = await _keep(path, caller, workspace)

    assert result == INVENTORY_UNAVAILABLE.format(path=str(path))
    assert _marks(db) == []

async def test_a_shared_entry_the_caller_cannot_write_is_refused(db, workspace, on_the_test_connection):
    """A caller ``write_file`` would refuse cannot Keep it: one write authority."""
    caller = _thread(db, "caller")
    shared = workspace / "working"
    shared.mkdir()
    path = shared / "list.csv"
    path.write_text("a,b\n")

    from tools.keep_file import NOT_YOURS

    result = await _keep(path, caller, workspace)

    assert result == NOT_YOURS.format(path=str(path))
    assert _marks(db) == []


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

async def test_a_malformed_start_date_is_refused_and_nothing_is_written(
    db, workspace, on_the_test_connection,
):
    """Round 1 wrote the mark and then raised on the date the reader could not parse."""
    caller = _thread(db, "caller")
    path = _file(workspace, caller)
    db.execute("UPDATE file_cleanup_rollout SET rolled_out_at = 'not a date'")
    db.commit()

    from tools.keep_file import NO_ROLLOUT

    result = await _keep(path, caller, workspace)

    assert result == NO_ROLLOUT
    assert _marks(db) == []


async def test_a_readback_failure_still_says_the_entry_is_kept(
    db, workspace, on_the_test_connection, monkeypatch,
):
    """The mark has committed by then, so the answer says what is stored."""
    import registry.keep_state as keep_state_module

    caller = _thread(db, "caller")
    path = _file(workspace, caller, "scratch/notes.md")

    def refuse(*_args, **_kwargs):
        raise OSError("entry could not be read")

    monkeypatch.setattr(keep_state_module, "keep_state", refuse)

    from tools.keep_file import READBACK_FAILED

    result = await _keep(path, caller, workspace)

    entry = workspace / ".threads" / caller / "scratch"
    assert result == READBACK_FAILED.format(entry=entry, error="entry could not be read")
    (mark,) = _marks(db)
    assert mark["path"] == str(path.resolve())
