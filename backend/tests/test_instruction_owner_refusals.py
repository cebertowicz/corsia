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


def _ship_has_an_owner(monkeypatch):
    monkeypatch.setattr("registry.instruction_owners.workflow_owner",
                        lambda file, db: "ship-owner" if file.workflow_ref == "ship" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("relative", "owner", "expected"), [
    ("context/RULES.md", "lead", INSTRUCTION),
    ("shared/standards/ship.md", "ship-owner", STANDARDS),
    (".threads/agent-a/context/RESPONSIBILITY.md", "agent-a", AGENT_OWN),
])
async def test_the_tool_refuses_each_kind_with_its_text_and_changes_nothing(
        workspace, monkeypatch, relative, owner, expected):
    from tools.artifact_ownership import ArtifactRehomeTool

    _ship_has_an_owner(monkeypatch)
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


def test_the_owner_picker_refuses_with_409_and_changes_nothing(workspace):
    from fastapi.testclient import TestClient

    from api.registry_ownership import router
    from infra.auth import require_human_user

    path, artifact = _file(workspace, "context/RULES.md", "lead")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_human_user] = lambda: PERSON
    client = TestClient(app)
    refused = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "agent-b"})
    assert refused.status_code == 409 and refused.json()["detail"] == INSTRUCTION
    assert _owner(path) == "lead"
    taken = client.put(f"/api/artifacts/{artifact['id']}/ownership", json={"owner": "user"})
    assert taken.status_code == 200 and _owner(path) == "ui"
