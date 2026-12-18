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
    from infra import config
    from tools import sandbox_config

    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", root)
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


def _thread(db, prefix: str, *, parent: str | None = None) -> str:
    """A thread row, optionally registered as a child of another thread."""
    thread_id = make_session(db, prefix=prefix)
    if parent is not None:
        db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (parent, thread_id))
        db.commit()
    return thread_id


def _file(root: Path, thread_id: str, relative: str = "loose.md") -> Path:
    path = root / ".threads" / thread_id / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("work")
    return path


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
    caller = _thread(db, "caller")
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