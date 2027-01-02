"""An agent's own instruction file gets its owner at the save, so the step that loads it gets it.

Real file tools, real registry, real plan tool and real scope roots: only the path gate is opened,
as the composed standards probe does.
"""
from pathlib import Path

import pytest

from infra.database import get_db
from registry import service as registry_service
from tests.event_routing_helpers import mk_thread
from tests.project_ref_helpers import select_workspace
from tests.test_workflow_runs import SHIP_BODY, SHIP_STEPS, Run
from tools.filesystem_edit import EditFileTool
from tools.filesystem_rw import WriteFileTool

pytestmark = pytest.mark.asyncio

REASON = "A correction about care"


@pytest.fixture(autouse=True)
def _open_paths(monkeypatch):
    from tools import filesystem_edit, filesystem_rw, host_access_gate
    from tools.filesystem_gate import AuthorizedPath

    async def allow_file_action(**_kwargs):
        return host_access_gate.HostActionAuthorization()

    async def allow_file_path(*, params, **_kwargs):
        return AuthorizedPath(Path(params["path"]), reviewed=False)

    monkeypatch.setattr(host_access_gate, "authorize_host_action", allow_file_action)
    monkeypatch.setattr(filesystem_rw, "_resolve_path_for_action", allow_file_path)
    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", allow_file_path)


@pytest.fixture
def own(isolated_db, tmp_path, monkeypatch):
    """``(workspace, agent, folder)``: a workspace, one thread, and that thread's own standards folder."""
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    agent = mk_thread("own-agent")
    folder = workspace / ".threads" / agent / "shared" / "standards"
    folder.mkdir(parents=True)
    return workspace, agent, folder


def _owner(path):
    """The file's recorded owner, read from its own connection as a step start reads it."""
    from registry.instruction_owners import recorded_owner

    db = get_db()
    try:
        return recorded_owner(path, db=db)
    finally:
        db.close()


async def test_the_saved_own_file_has_its_owner_at_once(own):
    workspace, agent, folder = own
    path = folder / "ship.md"

    saved = await WriteFileTool(workspace=workspace).execute(
        str(path), "Be careful.\n", _thread_id=agent, reason=REASON)

    assert saved.startswith("Successfully wrote "), saved
    assert path.read_text() == "Be careful.\n"
    assert _owner(path) == agent


async def test_the_step_is_handed_the_file_the_agent_saved(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})
    workspace = (tmp_path / "workspace").resolve()
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    path = workspace / ".threads" / run.thread_id / "shared" / "standards" / "ship.md"

    saved = await WriteFileTool(workspace=workspace).execute(
        str(path), "Be careful.\n", _thread_id=run.thread_id, reason=REASON)
    assert saved.startswith("Successfully wrote "), saved

    draft, _review, _polish = [step["id"] for step in (await run.start("ship"))["steps"]]
    started = await run.update("start", {"node_id": draft, "expected_revision": run.revision(draft)})

    assert "not_attached" not in started["standards"], started["standards"]
    [entry] = started["standards"]["files"]
    assert entry["path"] == str(path) and entry["text"] == "Be careful.\n"
    assert entry["scope"] == "agent"


async def test_a_second_save_leaves_the_owner_alone(own):
    """A file that already has its owner keeps it: the second save changes no owner."""
    workspace, agent, folder = own
    path = folder / "ship.md"
    tool = WriteFileTool(workspace=workspace)
    first = await tool.execute(str(path), "Be careful.\n", _thread_id=agent, reason=REASON)
    assert first.startswith("Successfully wrote "), first
    assert _owner(path) == agent

    again = await tool.execute(
        str(path), "Be even more careful.\n", _thread_id=agent, reason="A second correction")

    assert again.startswith("Successfully wrote "), again
    assert path.read_text() == "Be even more careful.\n"
    assert _owner(path) == agent


async def test_the_edit_tool_gives_the_owner_too(own):
    workspace, agent, folder = own
    path = folder / "ship.md"
    path.write_text("Be careful.\n")

    edited = await EditFileTool(workspace=workspace).execute(
        str(path), "careful.", "careful indeed.", _thread_id=agent, reason=REASON)

    assert edited.startswith("Successfully edited "), edited
    assert path.read_text() == "Be careful indeed.\n"
    assert _owner(path) == agent


async def test_an_ordinary_file_gets_no_owner_this_way(own):
    workspace, agent, _folder = own
    path = workspace / ".threads" / agent / "notes" / "draft.md"

    saved = await WriteFileTool(workspace=workspace).execute(
        str(path), "Nothing yet.\n", _thread_id=agent)

    assert saved.startswith("Successfully wrote "), saved
    assert _owner(path) is None


async def test_a_failing_owner_call_leaves_the_save_good(own, monkeypatch):
    from registry import instruction_owners

    workspace, agent, folder = own
    path = folder / "ship.md"

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the registry is unreachable")

    monkeypatch.setattr(instruction_owners, "ensure_owner", refuse)
    saved = await WriteFileTool(workspace=workspace).execute(
        str(path), "Be careful.\n", _thread_id=agent, reason=REASON)

    assert saved.startswith("Successfully wrote "), saved
    assert path.read_text() == "Be careful.\n"
    assert _owner(path) is None