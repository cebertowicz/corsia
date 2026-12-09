"""Giving an instruction or standards file to an agent who may not own it is refused, the same way everywhere.

Real registry and ownership routes on a fresh workspace: the tool, the rehome API and the owner picker.
Expected texts are written out in full so a change to the wording fails here.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from auth_fixtures import OWNER_USER
from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from registry import service as registry_service
from registry.instruction_owners import recorded_owner
from tests.project_ref_helpers import select_workspace
from tests.skill_sidecar_helpers import workflow_skill

PERSON = {"id": OWNER_USER, "token_kind": "session"}

INSTRUCTION = (
    "`context/RULES.md` is an instruction file every agent in this workspace loads, so only the person or "
    "Lead agent (this scope's lead) may own it. Ownership was not changed. Hand it to one of them instead; "
    "to change what it says, suggest the edit with `doc_comment_create`."
)
STANDARDS = (
    "`shared/standards/ship.md` holds the standards for the ship workflow, so only the person or Ship owner "
    "(that workflow's owner) may own it. Ownership was not changed. Hand it to one of them instead; to change "
    "what it says, suggest the edit with `doc_comment_create`."
)
AGENT_OWN = (
    "`.threads/agent-a/context/RESPONSIBILITY.md` is Agent A's own instructions, so only Agent A or the person "
    "may own it. Ownership was not changed."
)
PERSON_PICKS = "Couldn’t change the owner. Agents follow this document as instructions, so pick {agents}."
PERSON_ONLY = "Couldn’t change the owner. Agents follow this document as instructions, so only you can own it."
NOT_THERE = "Artifact or thread not found"
GONE = "Couldn’t find this document. Reload the page to see where it is."


@pytest.fixture
def workspace(isolated_db, tmp_path, monkeypatch):
    root = (tmp_path / "workspace").resolve()
    root.mkdir()
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [root])
    db = get_db()
    try:
        for thread_id, title in (("lead", "Lead agent"), ("agent-a", "Agent A"), ("agent-b", "Agent B"),
                                 ("ship-owner", "Ship owner")):
            db.execute(
                "INSERT INTO threads (id,user_id,title,agent_enabled,created_at,updated_at) VALUES (?,?,?,1,'t','t')",
                (thread_id, OWNER_USER, title))
        assert set_scope_coordinator(WORKSPACE_SCOPE, "lead", db=db)
        db.commit()
    finally:
        db.close()
    return root


def _file(root: Path, relative: str, owner: str) -> tuple[Path, dict]:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# rules\n")
    db = get_db()
    try:
        artifact = registry_service.register_write_strict(owner, str(path), db=db)
        db.commit()
        return path, artifact
    finally:
        db.close()


def _owner(path: Path) -> str | None:
    db = get_db()
    try:
        return recorded_owner(path, db=db)
    finally:
        db.close()


def _moves_while_judged(monkeypatch, artifact: dict, target: Path, mover: str) -> None:
    """Move the document to ``target`` right after its owner change is judged, before the write transaction."""
    from api import registry_ownership
    from registry import instruction_owners
    from registry.relocate import relocate_artifact

    real = instruction_owners.check_owner_change

    def judged_then_moved(*args, **kwargs):
        check = real(*args, **kwargs)
        target.parent.mkdir(parents=True, exist_ok=True)
        relocate_artifact(artifact["id"], str(target), actor_thread_id=mover)
        return check
    monkeypatch.setattr(instruction_owners, "check_owner_change", judged_then_moved)
    monkeypatch.setattr(registry_ownership, "check_owner_change", judged_then_moved)


def _picker():
    from fastapi.testclient import TestClient

    from api.registry_ownership import router
    from infra.auth import require_human_user

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_human_user] = lambda: PERSON
    return TestClient(app)


@pytest.mark.asyncio
@pytest.mark.parametrize(("relative", "owner", "expected"), [
    ("context/RULES.md", "lead", INSTRUCTION),
    ("shared/standards/ship.md", "ship-owner", STANDARDS),
    (".threads/agent-a/context/RESPONSIBILITY.md", "agent-a", AGENT_OWN),
])
async def test_the_tool_refuses_each_kind_with_its_text_and_changes_nothing(
        workspace, relative, owner, expected):
    from tools.artifact_ownership import ArtifactRehomeTool

    workflow_skill(workspace, "ship", owner="ship-owner")
    path, artifact = _file(workspace, relative, owner)
    out = await ArtifactRehomeTool().execute(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id="agent-b", reason="hand over", _thread_id=owner)
    assert out == f"Error: {expected}"
    assert _owner(path) == owner


@pytest.mark.asyncio
async def test_the_tool_still_hands_an_instruction_file_to_an_allowed_owner(workspace):
    from tools.artifact_ownership import ArtifactRehomeTool

    path, artifact = _file(workspace, ".threads/agent-a/shared/standards/notes.md", "lead")
    out = await ArtifactRehomeTool().execute(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id="agent-a", reason="its own", _thread_id="lead")
    assert json.loads(out)["new_owner_thread_id"] == "agent-a" and _owner(path) == "agent-a"


@pytest.mark.asyncio
async def test_the_rehome_api_refuses_with_409_and_changes_nothing(workspace, monkeypatch):
    from api import registry_ownership

    path, artifact = _file(workspace, "context/RULES.md", "lead")
    monkeypatch.setattr(registry_ownership, "authenticate", lambda _token: {"id": OWNER_USER})
    app = FastAPI()
    app.include_router(registry_ownership.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/artifacts/rehome?token=t", json={
            "integration": artifact["integration"], "type": artifact["type"], "external_id": artifact["external_id"],
            "new_owner_thread_id": "agent-b", "actor_thread_id": "lead", "authority": "current-owner-handoff",
            "reason": "hand over"})
    assert response.status_code == 409 and response.json()["detail"] == INSTRUCTION
    assert _owner(path) == "lead"


@pytest.mark.parametrize(("relative", "owner", "agents", "offered"), [
    ("context/RULES.md", "lead", "yourself or Lead agent", ["lead"]),
    ("shared/standards/ship.md", "ship-owner", "yourself or Ship owner", ["ship-owner"]),
    (".threads/agent-a/shared/standards/ship.md", "agent-a", "yourself, Agent A or Ship owner", ["agent-a", "ship-owner"]),
])
def test_the_owner_picker_refuses_with_409_in_the_persons_words_and_changes_nothing(
        workspace, relative, owner, agents, offered):
    workflow_skill(workspace, "ship", owner="ship-owner")
    path, artifact = _file(workspace, relative, owner)
    client = _picker()
    refused = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    assert (refused.status_code, refused.json()["detail"]) == (409, PERSON_PICKS.format(agents=agents))
    # The refusal carries what may be picked now, so a picker opened before the rule changed stops offering the refused agent.
    assert refused.json()["ownership"]["owner_choices"] == offered
    assert _owner(path) == owner
    taken = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "user"})
    assert taken.status_code == 200 and _owner(path) == "ui"


def _opened(path: Path) -> dict:
    """The ownership view the document's header gets when the person opens the file."""
    from api.files_load import read_document

    return read_document(str(path), OWNER_USER, None, None)["ownership"]


@pytest.mark.parametrize(("relative", "owner", "offered"), [
    ("context/RULES.md", "lead", ["lead"]),
    ("shared/standards/ship.md", "ship-owner", ["ship-owner"]),
    (".threads/agent-a/shared/standards/ship.md", "agent-a", ["agent-a", "ship-owner"]),
    ("notes/plan.md", "agent-a", None),  # an ordinary document: every agent is offered
])
def test_the_owner_picker_offers_only_the_agents_who_may_own_the_file(workspace, relative, owner, offered):
    """What is offered is what is accepted: no pick the picker shows is refused, and supervisors are not narrowed."""
    workflow_skill(workspace, "ship", owner="ship-owner")
    path, artifact = _file(workspace, relative, owner)
    view = _opened(path)
    assert view["owner_choices"] == offered
    assert [choice["id"] for choice in view["choices"]] == ["agent-a", "agent-b", "lead", "ship-owner"]
    client = _picker()
    for agent in offered if offered is not None else ["agent-b"]:
        picked = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": agent})
        assert picked.status_code == 200 and _owner(path) == agent
        assert picked.json()["ownership"]["owner_choices"] == offered
    supervised = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"supervisor_thread_id": "agent-b"})
    assert supervised.status_code == 200 and supervised.json()["ownership"]["owner_choices"] == offered


def test_the_owner_picker_offers_no_agent_for_a_file_only_the_person_can_own(workspace):
    db = get_db()
    try:
        set_scope_coordinator(WORKSPACE_SCOPE, None, db=db)  # a workspace with no CORSIA agent yet
        db.commit()
    finally:
        db.close()
    path, _artifact = _file(workspace, "context/RULES.md", "agent-a")  # owned from before the rule
    assert _opened(path)["owner_choices"] == []


def test_the_owner_picker_says_only_the_person_can_own_a_file_with_no_agent_to_pick(workspace):
    db = get_db()
    try:
        set_scope_coordinator(WORKSPACE_SCOPE, None, db=db)  # a workspace with no CORSIA agent yet
        db.commit()
    finally:
        db.close()
    path, artifact = _file(workspace, "context/RULES.md", "agent-a")  # owned from before the rule
    refused = _picker().put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    assert (refused.status_code, refused.json()["detail"]) == (409, PERSON_ONLY)
    assert refused.json()["ownership"]["owner_choices"] == []
    assert _owner(path) == "agent-a"


@pytest.mark.asyncio
async def test_no_route_reads_the_workflows_owner_inside_its_write_transaction(workspace, monkeypatch):
    """The read resolves skills from disk; held under the one writer, every other write in the app waits."""
    from api import registry_ownership
    from registry import instruction_owners
    from tools.artifact_ownership import ArtifactRehomeTool

    workflow_skill(workspace, "ship", owner="ship-owner")
    path, artifact = _file(workspace, "shared/standards/ship.md", "ship-owner")
    real, in_transaction = instruction_owners.workflow_owner, []

    def recorded(file, *, db):
        in_transaction.append(db.in_transaction)
        return real(file, db=db)
    monkeypatch.setattr(instruction_owners, "workflow_owner", recorded)
    named = {"integration": artifact["integration"], "type": artifact["type"], "external_id": artifact["external_id"]}

    out = await ArtifactRehomeTool().execute(
        **named, new_owner_thread_id="agent-b", reason="hand over", _thread_id="ship-owner")
    monkeypatch.setattr(registry_ownership, "authenticate", lambda _token: {"id": OWNER_USER})
    app = FastAPI()
    app.include_router(registry_ownership.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        rehome = await client.post("/api/artifacts/rehome", params={"token": "any"}, json={
            **named, "new_owner_thread_id": "agent-b", "actor_thread_id": "ship-owner",
            "authority": "current-owner-handoff", "reason": "hand over"})
    picked = _picker().put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    assert _opened(path)["owner_choices"] == ["ship-owner"]  # opening the document reads it for the picker
    taken = _picker().put(f"/api/artifacts/{artifact['id']}/ownership", json={"supervisor_thread_id": "agent-b"})

    assert in_transaction == [False] * 6 and taken.status_code == 200  # the agent pick reads twice: the check, then the picker
    assert out == f"Error: {STANDARDS}"
    assert (rehome.status_code, rehome.json()["detail"]) == (409, STANDARDS)
    assert (picked.status_code, picked.json()["detail"]) == (409, PERSON_PICKS.format(agents="yourself or Ship owner"))
    assert _owner(path) == "ship-owner"


# --- a file that moves between the judgment and the write is not handed over ---------------------
# The tool and the rehome API name a document by its place, so they no longer find it; the owner
# picker names it by id, so it asks whether the file moved.

@pytest.mark.asyncio
async def test_the_tool_does_not_find_a_file_that_moved_into_the_instruction_folder_while_judged(workspace, monkeypatch):
    from tools.artifact_ownership import ArtifactRehomeTool

    _path, artifact = _file(workspace, "notes/RULES.md", "lead")
    target = workspace / "context" / "RULES.md"
    _moves_while_judged(monkeypatch, artifact, target, "lead")
    out = await ArtifactRehomeTool().execute(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id="agent-b", reason="hand over", _thread_id="lead")
    assert out == f"Error: {NOT_THERE}"
    assert target.is_file() and _owner(target) == "lead"


@pytest.mark.asyncio
async def test_the_rehome_api_does_not_find_a_file_that_moved_while_judged(workspace, monkeypatch):
    from api import registry_ownership

    _path, artifact = _file(workspace, "notes/RULES.md", "lead")
    target = workspace / "context" / "RULES.md"
    _moves_while_judged(monkeypatch, artifact, target, "lead")
    monkeypatch.setattr(registry_ownership, "authenticate", lambda _token: {"id": OWNER_USER})
    app = FastAPI()
    app.include_router(registry_ownership.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/artifacts/rehome", params={"token": "any"}, json={
            "integration": artifact["integration"], "type": artifact["type"], "external_id": artifact["external_id"],
            "new_owner_thread_id": "agent-b", "actor_thread_id": "lead", "authority": "current-owner-handoff",
            "reason": "hand over"})
    assert (response.status_code, response.json()["detail"]) == (404, NOT_THERE)
    assert target.is_file() and _owner(target) == "lead"


def test_the_owner_picker_reads_a_file_that_moved_while_judged_as_missing(workspace, monkeypatch):
    _path, artifact = _file(workspace, "notes/RULES.md", "lead")
    target = workspace / "context" / "RULES.md"
    _moves_while_judged(monkeypatch, artifact, target, "lead")
    refused = _picker().put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    assert (refused.status_code, refused.json()["detail"]) == (404, GONE)
    assert target.is_file() and _owner(target) == "lead"


def test_the_ownership_read_gives_the_view_the_refusal_carries(workspace):
    _path, artifact = _file(workspace, "context/RULES.md", "lead")
    client = _picker()
    refused = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    read = client.get(f"/api/artifacts/{artifact['id']}/ownership")
    assert read.status_code == 200 and read.json() == {"ownership": refused.json()["ownership"]}


def test_the_ownership_read_narrows_an_instruction_files_owner_choices_to_the_lead(workspace):
    _path, artifact = _file(workspace, "context/RULES.md", "lead")
    assert _picker().get(f"/api/artifacts/{artifact['id']}/ownership").json()["ownership"]["owner_choices"] == ["lead"]


def test_the_ownership_read_follows_a_lead_change_without_a_reload(workspace):
    _path, artifact = _file(workspace, "context/RULES.md", "lead")
    client = _picker()
    assert client.get(f"/api/artifacts/{artifact['id']}/ownership").json()["ownership"]["owner_choices"] == ["lead"]
    db = get_db()
    try:
        assert set_scope_coordinator(WORKSPACE_SCOPE, "agent-a", db=db)
        db.commit()
    finally:
        db.close()
    offered = client.get(f"/api/artifacts/{artifact['id']}/ownership").json()["ownership"]["owner_choices"]
    assert offered == ["agent-a"] and "lead" not in offered


def test_the_ownership_read_treats_an_unknown_document_as_missing(workspace):
    response = _picker().get("/api/artifacts/no-such-document/ownership")
    assert (response.status_code, response.json()["detail"]) == (404, GONE)


def test_the_ownership_read_treats_someone_elses_document_as_missing(workspace, monkeypatch):
    from api import registry_ownership

    _path, artifact = _file(workspace, "context/RULES.md", "lead")
    monkeypatch.setattr(registry_ownership, "may_access_artifact", lambda *_a, **_k: False)
    response = _picker().get(f"/api/artifacts/{artifact['id']}/ownership")
    assert (response.status_code, response.json()["detail"]) == (404, GONE)
