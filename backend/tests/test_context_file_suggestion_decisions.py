"""A workspace context file follows its owner like any other document.

The person types into one and decides suggestions on it; an agent that does not own it
suggests, and its own accept is refused by ownership. Only the generated System projection
stays read-only through the document API.
"""

from __future__ import annotations

import json
import uuid

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots  # noqa: F401

pytestmark = pytest.mark.integration

BODY = "# Team notes\n\nReplies stay short.\n\nDates use the ISO format.\n"


@pytest.fixture
def context_file(integration_workspace):
    from infra import config

    assert config.WORKSPACE.resolve() == integration_workspace.resolve()
    path = integration_workspace / "context" / f"50-NOTES-{uuid.uuid4().hex[:8]}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BODY)
    yield path
    path.unlink(missing_ok=True)


async def _suggest(thread_id, path, quote, replacement):
    from tools.documents import DocCommentCreateTool

    result = json.loads(await DocCommentCreateTool().execute(
        doc_path=str(path), quote=quote, replacement=replacement, _thread_id=thread_id))
    assert "comment" in result, result
    return result["comment"]


async def _hand_to_person(artifact_id, actor):
    from infra.database import get_db
    from registry import models
    from tools.artifact_ownership import ArtifactRehomeTool

    db = get_db()
    try:
        artifact = models.get_artifact(artifact_id, db=db)
    finally:
        db.close()
    result = json.loads(await ArtifactRehomeTool().execute(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id="user", reason="The person owns their profile", _thread_id=actor,
    ))
    assert result.get("new_owner_thread_id") == "ui", result


@pytest.mark.asyncio
async def test_the_person_types_accepts_and_accepts_all_on_a_workspace_context_file(
    integration_client, context_file, _registrable_roots,  # noqa: F811
):
    agent = _mk_thread(integration_client, _OWNER, title="Workspace agent")
    first = await _suggest(agent, context_file, "stay short", "stay short and plain")

    accepted = integration_client.post(
        f"/api/comments/{first['id']}/decision?token={_OWNER}", json={"decision": "accept"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["comment"]["decision"] == "accepted"
    assert "stay short and plain." in context_file.read_text()

    second = await _suggest(agent, context_file, "ISO format", "ISO format, always")
    all_open = integration_client.post(
        f"/api/artifacts/{second['artifact_id']}/suggestions/accept-all?token={_OWNER}")
    assert all_open.status_code == 200, all_open.text
    assert context_file.read_text().endswith("Dates use the ISO format, always.\n")

    revision = integration_client.get(
        f"/api/files/revision?token={_OWNER}&path={context_file}")
    assert revision.status_code == 200, revision.text
    assert revision.json()["writable"] is True

    typed = context_file.read_text() + "Typed by the person.\n"
    saved = integration_client.put(
        f"/api/files/content?token={_OWNER}", json={"path": str(context_file), "text": typed})
    assert saved.status_code == 200, saved.text
    assert context_file.read_text() == typed


@pytest.mark.asyncio
async def test_an_agent_suggests_on_the_persons_context_file_and_its_accept_is_refused(
    integration_client, context_file, _registrable_roots,  # noqa: F811
):
    from tools.documents import DocCommentUpdateTool

    from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
    from infra.database import get_db

    agent = _mk_thread(integration_client, _OWNER, title="Workspace agent")
    # The workspace's lead is this file's default owner, so it leads before the file is first seen:
    # a comment no longer makes its author the owner, whichever lead an earlier test left behind.
    db = get_db()
    try:
        assert set_scope_coordinator(WORKSPACE_SCOPE, agent, db=db)
        db.commit()
    finally:
        db.close()
    suggestion = await _suggest(agent, context_file, "stay short", "are brief")
    await _hand_to_person(suggestion["artifact_id"], agent)

    by_agent = await DocCommentUpdateTool().execute(
        comment_id=suggestion["id"], decision="accept", _thread_id=agent)
    assert by_agent.startswith("Error"), by_agent
    assert context_file.read_text() == BODY

    accepted = integration_client.post(
        f"/api/comments/{suggestion['id']}/decision?token={_OWNER}", json={"decision": "accept"})
    assert accepted.status_code == 200, accepted.text
    assert "Replies are brief." in context_file.read_text()


async def _in_process_put(actor, path, text):
    """PUT /api/files/content the way an agent's corsia_api call runs it: in process, as the person."""
    from auth_fixtures import OWNER_USER
    from main import app
    from tools.corsia_api import _scope, call_application

    scope, payload = _scope("PUT", "/api/files/content", {}, {"path": str(path), "text": text}, actor=actor)
    return await call_application(app, scope, payload, OWNER_USER, actor)


@pytest.mark.asyncio
async def test_an_in_process_agent_request_never_saves_a_workspace_context_file(
    integration_client, context_file,
):
    """corsia_api authenticates as the person, so ownership can't tell it apart; that path stays refused."""
    agent = _mk_thread(integration_client, _OWNER, title="Workspace agent")
    result = await _in_process_put(agent, context_file, BODY + "Overwritten.\n")
    assert result["status"] == 403, result
    assert context_file.read_text() == BODY


@pytest.mark.asyncio
async def test_an_in_process_agent_request_still_saves_an_ordinary_document(
    integration_client, integration_workspace,
):
    """The refusal is for workspace context files only; other documents save on this path as before."""
    agent = _mk_thread(integration_client, _OWNER, title="Workspace agent")
    path = integration_workspace / f"in-process-{uuid.uuid4().hex[:8]}.md"
    path.write_text("# Notes\n")
    try:
        result = await _in_process_put(agent, path, "# Notes\n\nSaved in process.\n")
        assert result["status"] == 200, result
        assert path.read_text() == "# Notes\n\nSaved in process.\n"
    finally:
        path.unlink(missing_ok=True)


def test_agents_cannot_reach_the_person_decision_routes():
    from tools.conductor_api_policy import off_limits

    for path in ("/api/comments/c/decision", "/api/artifacts/a/suggestions/accept-all",
                 "/api/artifacts/a/suggestions/history"):
        assert off_limits(path, "POST"), path
