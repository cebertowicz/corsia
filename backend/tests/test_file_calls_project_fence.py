"""A file an agent names through ``corsia_api`` is held to its project, however the call spells or carries it.

The same real tools, routes and two-project workspace as ``test_document_calls_project_fence``, which covers
the routes that take a registered document.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from api import fs_browse
from doceditor import review_requests as reviews
from registry import models
from tests.event_routing_helpers import mk_thread
from tests.test_artifact_tools_project_fence import (  # noqa: F401 - setup helpers and fixtures
    REFUSED,
    TEXT,
    _file,
    _owned,
    _reviewers,
    _write,
    no_review_run,
    two_projects,
    workspace,
)
from tests.test_document_calls_project_fence import _call, _corsia_agent, _document, _records
from tools.artifacts import ArtifactRegisterTool, ArtifactResolveTool
from tools.conductor_api_documents import SETUP_CALLS, holds_to_project
from tools.conductor_api_policy import registered_routes, route_class
from tools.document_reviews import create_request

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

SHA = hashlib.sha256(TEXT.encode()).hexdigest()


def _file_calls(path, **names):
    """Every route that takes a file by its path, as (method, route, query, body)."""
    named = {"path": str(path), **names}
    return [
        ("GET", "/api/files/content", named, None),
        ("GET", "/api/files/history", named, None),
        ("GET", "/api/files/revision", {key: named[key] for key in named if key != "thread_id"}, None),
        ("PUT", "/api/files/content", None, {**named, "text": "Changed.\n", "expected_sha256": SHA}),
        ("POST", "/api/files/history/restore", None, {**named, "version": "0" * 40, "base_sha256": SHA}),
        ("POST", "/api/files/register", None, named),
    ]


# --- the file routes -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["shared/doc.md", "working/notes.md"])
async def test_a_lead_is_refused_every_file_route_for_another_project(two_projects, name):  # noqa: F811
    path = _file(two_projects, "beta", name)
    before = _records()

    for method, route, query, body in _file_calls(path):
        result = await _call("alpha-lead", method, route, query=query, body=body)
        assert result == f"Error: `{path}` {REFUSED}", (method, route, result[:300])
    created = path.with_name("new.md")
    result = await _call("alpha-lead", "PUT", "/api/files/content",
                         body={"path": str(created), "text": "New.\n", "create": True})
    assert result == f"Error: `{created}` {REFUSED}"
    result = await _call("alpha-lead", "GET", "/api/fs/browse", query={"path": str(path.parent), "files": 1})
    assert result == f"Error: `{path.parent}` {REFUSED}"

    assert path.read_text() == TEXT and not created.exists() and _records() == before


@pytest.mark.asyncio
async def test_a_file_route_asks_about_the_project_chat_and_document_it_names(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    mine = _file(two_projects, "alpha", "shared/doc.md")

    for query, named in (
        ({"path": str(mine), "project_id": "beta"}, "beta"),
        ({"path": str(mine), "thread_id": "beta-agent"}, "beta-agent"),
    ):
        result = await _call("alpha-lead", "GET", "/api/files/content", query=query)
        assert result == f"Error: `{named}` {REFUSED}", (query, result[:300])
    assert await _call("alpha-lead", "GET", "/api/files/tree", query={"project_id": "beta"}) == f"Error: `beta` {REFUSED}"
    by_id = await _call("alpha-lead", "GET", "/api/files/revision", query={"path": str(mine), "artifact_id": artifact_id})
    assert by_id == f"Error: `{artifact_id}` {REFUSED}"


@pytest.mark.asyncio
async def test_a_file_route_is_asked_about_the_file_it_would_open(two_projects, monkeypatch):  # noqa: F811
    path = _file(two_projects, "beta", "shared/doc.md")
    link = two_projects / "projects" / "alpha" / "shared" / "link.md"
    link.symlink_to(path)
    monkeypatch.chdir(two_projects)
    monkeypatch.setenv("HOME", str(two_projects))

    for spelled in ("projects/beta/shared/doc.md", "~/projects/beta/shared/doc.md", str(link),
                    f"{path.parent}/x://../doc.md", f"{two_projects}/projects/alpha/../beta/shared/doc.md"):
        result = await _call("alpha-lead", "GET", "/api/files/content", query={"path": spelled})
        assert result == f"Error: `{path}` {REFUSED}", (spelled, result[:300])


@pytest.mark.asyncio
async def test_a_lead_keeps_its_own_projects_files(two_projects):  # noqa: F811
    path = _file(two_projects, "beta", "working/notes.md")

    for method, route, query, body in _file_calls(path, project_id="beta", thread_id="beta-lead"):
        if route.endswith("/restore"):
            continue  # there is no earlier version to restore
        result = json.loads(await _call("beta-lead", method, route, query=query, body=body))
        assert result["status"] == 200, (method, route, result)
    assert path.read_text() == "Changed.\n"
    tree = json.loads(await _call("beta-lead", "GET", "/api/files/tree", query={"project_id": "beta"}))
    assert "shared/doc.md" in {node["rel"] for root in tree["data"]["roots"] for node in root["nodes"]}


@pytest.mark.asyncio
async def test_project_folder_names_and_the_workspaces_own_files_stay_open(two_projects, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fs_browse, "WORKSPACE", two_projects)
    team = two_projects / "shared" / "team.md"

    browsed = json.loads(await _call("alpha-lead", "GET", "/api/fs/browse", query={"path": str(two_projects / "projects")}))
    read = json.loads(await _call("alpha-lead", "GET", "/api/files/content", query={"path": str(team)}))
    tree = json.loads(await _call("alpha-lead", "GET", "/api/files/tree"))

    assert {"alpha", "beta"} <= {entry["name"] for entry in browsed["data"]["dirs"]}
    assert read["data"]["text"] == TEXT
    assert not [node for root in tree["data"]["roots"] for node in root["nodes"] if node["rel"].startswith("projects/")]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller, listed", [("alpha-lead", False), ("beta-lead", True)])
async def test_the_workspace_tree_leaves_out_another_projects_repository(two_projects, caller, listed):  # noqa: F811
    repo = two_projects / "code" / "beta-app"
    repo.mkdir(parents=True)
    (repo / "plan.md").write_text(TEXT)
    _write("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('beta','beta-app',?)", str(repo))

    tree = json.loads(await _call(caller, "GET", "/api/files/tree"))

    names = {node["rel"] for root in tree["data"]["roots"] for node in root["nodes"]}
    assert "shared/team.md" in names
    assert ("code/beta-app/plan.md" in names) is listed


@pytest.mark.asyncio
async def test_a_review_request_opens_the_document_not_its_file(two_projects, no_review_run):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    _reviewers("alpha-lead")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")
    create_request(person, reviewer="alpha-lead", note=None, client_id="key", artifact_id=artifact_id)

    record = json.loads(await _call("alpha-lead", "GET", "/api/artifacts/resolve", query={"path": str(path)}))
    opened = await _call("alpha-lead", "GET", "/api/files/content", query={"path": str(path)})

    assert record["data"]["artifact"]["id"] == artifact_id
    assert opened == f"Error: `{path}` {REFUSED}"


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_the_corsia_agent_keeps_files_except_in_a_local_only_project(two_projects, local_only):  # noqa: F811
    _corsia_agent()
    if local_only:
        _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")
    path = _file(two_projects, "beta", "working/notes.md")

    for method, route, query, body in _file_calls(path, project_id="beta"):
        if route.endswith("/restore") and not local_only:
            continue
        result = await _call("corsia-agent", method, route, query=query, body=body)
        if local_only:
            assert result.startswith("Error: ") and "is in Local only project `beta`" in result, (route, result[:300])
        else:
            assert json.loads(result)["status"] == 200, (method, route, result[:300])


# --- a path or identity spelled another way --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_path_that_looks_like_an_address_still_names_its_file(two_projects):  # noqa: F811
    path, _artifact_id = await _document(two_projects)
    spelled = f"{path.parent}/x://../doc.md"
    before = _records()

    for method, route, query, body in (
        ("GET", "/api/artifacts/resolve", {"path": spelled}, None),
        ("POST", "/api/artifacts/register", None,
         {"integration": "web", "type": "link", "external_id": "a", "path": spelled, "parent_thread_id": "alpha-lead"}),
    ):
        result = await _call("alpha-lead", method, route, query=query, body=body)
        assert result == f"Error: `{path}` {REFUSED}", (route, result[:300])

    assert _records() == before


@pytest.mark.asyncio
async def test_a_recorded_path_that_looks_like_an_address_is_still_in_its_project(two_projects):  # noqa: F811
    path = _file(two_projects, "beta", "shared/doc.md")
    row = models.register_artifact(integration="web", type="link", external_id="odd",
                                   path=f"{path.parent}/x://../doc.md", parent_thread_id="beta-agent")

    by_tool = await ArtifactResolveTool(two_projects).execute(_thread_id="alpha-agent", artifact_id=row["id"])
    by_change = await _call("alpha-lead", "PATCH", f"/api/artifacts/{row['id']}", body={"description": "Changed"})

    assert by_tool == by_change == f"Error: `{row['id']}` {REFUSED}"


@pytest.mark.asyncio
async def test_an_unregistered_identity_that_is_a_plain_path_names_its_file(two_projects):  # noqa: F811
    path = _file(two_projects, "beta", "shared/doc.md")
    identity = {"integration": "workspace", "type": "document", "external_id": str(path)}
    before = _records()

    by_tool = await ArtifactRegisterTool(two_projects).execute(
        **identity, description="Notes", _thread_id="alpha-agent")
    looked_up = await _call("alpha-lead", "GET", "/api/artifacts/resolve", query=identity)
    registered = await _call("alpha-lead", "POST", "/api/artifacts/register",
                             body={**identity, "parent_thread_id": "alpha-lead"})

    assert by_tool == looked_up == registered == f"Error: `{path}` {REFUSED}"
    assert _records() == before


@pytest.mark.asyncio
async def test_an_address_names_no_file(two_projects):  # noqa: F811
    link = {"integration": "web", "type": "link", "external_id": "https://example.com/a"}

    registered = json.loads(await _call(
        "alpha-lead", "POST", "/api/artifacts/register",
        body={**link, "path": link["external_id"], "parent_thread_id": "alpha-lead"}))

    assert registered["status"] == 200
    assert json.loads(await _call("alpha-lead", "GET", "/api/artifacts/resolve", query=link))["data"]["found"] is True


# --- the reason reaches the agent ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Café Zürich", "100%25 Beta", "B" * 600])
async def test_a_refusal_keeps_its_reason_whatever_the_project_is_called(two_projects, name):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    _write("UPDATE projects SET name=? WHERE id='beta'", name)

    result = json.loads(await _call(
        "alpha-lead", "POST", "/api/delegation/docs/comments",
        body={"artifact_id": artifact_id, "quote": "The first line.", "body": "No"}))

    assert (result["status"], result.get("remedy")) == (403, f"`{artifact_id}` {REFUSED.replace('beta', name)}")


# --- every route -----------------------------------------------------------------------------------


def _names_a_file(field: str) -> bool:
    return field in {"path", "files", "external_id", "comment_id"} or field.endswith(("_path", "artifact_id"))


def _undeclared_body(route) -> bool:
    """Whether the route reads a body whose fields its signature doesn't name."""
    if (route.methods or set()) <= {"GET", "HEAD"}:
        return False
    declared = route.dependant.body_params
    return any(not hasattr(field.field_info.annotation, "model_fields") for field in declared) or (
        not declared and route.dependant.request_param_name is not None)


#: Routes whose bodies this test can't see into, each read by hand: none opens, saves, lists or returns a file,
#: document or comment the body names. An upload carries the file's bytes. ``/api/google/connect`` reads a Google
#: client file to start the person's sign-in, and its answer has nothing from the file.
READ_BY_HAND = frozenset({
    "PATCH /api/agents/{thread_id}",
    "POST /api/browser/{thread_id}/file-chooser/{chooser_id}",
    "PUT /api/credential-scope/{kind}/{credential_id}",
    "POST /api/delegation/threads",
    "POST /api/delegation/threads/{thread_id}/send",
    "POST /api/delegation/threads/{thread_id}/set-model",
    "PUT /api/devices",
    "POST /api/devices/code",
    "POST /api/devices/identity",
    "POST /api/devices/pair/finish",
    "POST /api/devices/pair/start",
    "POST /api/google/connect",
    "POST /api/keys",
    "PUT /api/mcp/accounts/{account_id}/mailhost/servers",
    "PUT /api/mcp/accounts/{account_id}/reach",
    "POST /api/mcp/import",
    "POST /api/mcp/servers",
    "PATCH /api/mcp/servers/{app_id}",
    "PUT /api/mcp/servers/{app_id}/reach",
    "POST /api/messages/connect",
    "POST /api/microsoft/connect",
    "PATCH /api/models/{model_id:path}/profile",
    "POST /api/providers/local/downloads",
    "POST /api/providers/local/setup",
    "PUT /api/relay/connection",
    "POST /api/saved-logins/offer/not-now",
    "POST /api/saved-logins/offer/save",
    "DELETE /api/saved-logins/{login_id}",
    "PATCH /api/settings",
    "PATCH /api/settings/models/{model_id:path}",
    "PUT /api/settings/network-servers/{server_id}/models/{model_id:path}/settings",
    "PUT /api/settings/network-servers/{server_id}/settings",
    "PUT /api/setup/account",
    "POST /api/setup/classifier",
    "POST /api/setup/classifier/recheck",
    "POST /api/setup/first-account",
    "POST /api/setup/local-download",
    "POST /api/setup/local-download/stop",
    "POST /api/setup/local-model",
    "POST /api/setup/local-model/stop",
    "PUT /api/setup/progress",
    "POST /api/setup/report",
    "POST /api/system/drain",
    "POST /api/system/drain/hard-cap",
    "POST /api/system/drain/ready",
    "POST /api/system/drain/update",
    "POST /api/system/host-resources/check-load",
    "POST /api/system/restart",
    "POST /api/system/restart-self",
    "POST /api/system/stop-local-model",
    "PUT /api/system/update-schedule",
    "POST /api/threads",
    "PUT /api/threads/{thread_id}/local-only",
    "POST /api/threads/{thread_id}/system-message",
    "POST /api/upload",
})


def test_every_route_that_takes_a_file_document_or_comment_asks_the_project_question():
    """A new route that names one is covered by its path, or this fails. So does one whose fields can't be seen."""
    from main import app

    uncovered, unread = {}, set()
    for route in registered_routes(app):
        dependant = getattr(route, "dependant", None)
        if dependant is None or route_class(route) != "open" or not route.path.startswith("/api/"):
            continue
        names = {field.name for field in (*dependant.path_params, *dependant.query_params)}
        for field in dependant.body_params:
            names |= set(getattr(field.field_info.annotation, "model_fields", {}))
        named = sorted(filter(_names_a_file, names))
        sets_up = {(method, route.path) for method in getattr(route, "methods", None) or ()} <= SETUP_CALLS
        if sets_up or holds_to_project(route.path) or route.path.startswith("/api/delegation/docs/"):
            continue
        if named:
            uncovered[route.path] = named
        if _undeclared_body(route):
            unread |= {f"{method} {route.path}" for method in route.methods}

    assert not uncovered, uncovered
    # Read a new one's handler. If it takes a file, document or comment, cover its path; if not, list it.
    assert unread == READ_BY_HAND, "\n".join(repr(r) for r in sorted(unread ^ READ_BY_HAND))


def test_every_call_that_changes_a_projects_folders_is_registered():
    from main import app

    registered = {(method, route.path) for route in registered_routes(app)
                  for method in getattr(route, "methods", None) or ()}
    assert registered >= SETUP_CALLS
