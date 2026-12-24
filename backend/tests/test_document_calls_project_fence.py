"""Every call an agent has on a shared document is held to its project, whichever way it names the document.

Real tools, real routes and a real registry in a fresh workspace with two projects, as in
``test_artifact_tools_project_fence``, which covers registering, moving and commenting.
"""
from __future__ import annotations

import json

import pytest

from infra.corsia_agent import set_corsia_agent
from infra.database import get_db
from registry import models
from tests.event_routing_helpers import mk_thread
from tests.test_artifact_tools_project_fence import (  # noqa: F401 - setup helpers and fixtures
    REFUSED,
    _comment,
    _comments_and_tags,
    _file,
    _owned,
    _reviewers,
    _write,
    no_review_run,
    two_projects,
    workspace,
)
from tools.artifact_list import LEFT_OUT_NOTICE, ArtifactListTool
from tools.artifact_ownership import ArtifactRehomeTool, ArtifactReleaseTool
from tools.artifact_tool_helpers import OWNER_ELSEWHERE
from tools.artifacts import ArtifactReconcileTool, ArtifactResolveTool, ArtifactUpdateTool
from tools.conductor_api_documents import names_a_document
from tools.conductor_api_policy import registered_routes, route_class
from tools.corsia_api import CorsiaApiTool
from tools.document_feedback import DocFeedbackSendTool
from tools.document_reviews import DocReviewRequestTool, create_request
from tools.documents import DocCommentCreateTool, DocCommentsListTool, DocCommentUpdateTool
from doceditor import review_requests as reviews

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


def _refusal(named) -> str:
    return f"Error: `{named}` {REFUSED}"


def _rows(sql, *params):
    db = get_db()
    try:
        return [dict(row) for row in db.execute(sql, params)]
    finally:
        db.close()


def _records():
    """Everything these calls could change about a document or its comments."""
    return (
        _rows("SELECT * FROM artifact_identities ORDER BY id"),
        _rows("SELECT * FROM artifact_registrations ORDER BY artifact_id, parent_thread_id"),
        _rows("SELECT * FROM doc_comments ORDER BY id"),
    )


def _identity(artifact_id) -> dict:
    row = models.get_artifact(artifact_id)
    return {key: row[key] for key in ("integration", "type", "external_id")}


async def _document(root, name="shared/doc.md", slug="beta"):
    """A registered document of the project's agent."""
    path = _file(root, slug, name)
    return path, await _owned(root, f"{slug}-agent", path)


async def _suggestion(root, thread_id, artifact_id, quote="The first line."):
    return json.loads(await DocCommentCreateTool(root).execute(
        quote=quote, replacement="Another line.", body="Shorter.", artifact_id=artifact_id,
        _thread_id=thread_id))["comment"]["id"]


async def _update_comment(comment_id, thread_id="alpha-agent", **fields):
    return await DocCommentUpdateTool().execute(comment_id, _thread_id=thread_id, **fields)


async def _call(actor, method, path, *, query=None, body=None):
    return await CorsiaApiTool().execute(method, path, query=query, body=body, _thread_id=actor)


# --- the tools -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_another_projects_document_cannot_be_looked_up_by_id_path_or_identity(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    unregistered = _file(two_projects, "beta", "working/notes.md")
    identity = _identity(artifact_id)
    resolve = ArtifactResolveTool(two_projects)

    assert await resolve.execute(_thread_id="alpha-agent", artifact_id=artifact_id) == _refusal(artifact_id)
    assert await resolve.execute(_thread_id="alpha-agent", **identity) == _refusal(identity["external_id"])
    # The same answer for a file that isn't registered, so it doesn't say which files are.
    for file in (path, unregistered):
        assert await resolve.execute(_thread_id="alpha-agent", path=str(file)) == _refusal(file)
    assert json.loads(await resolve.execute(_thread_id="beta-lead", artifact_id=artifact_id))["found"] is True


@pytest.mark.asyncio
async def test_a_document_recorded_only_by_its_identity_is_still_inside_its_project(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    resolve = ArtifactResolveTool(two_projects)

    _write("UPDATE artifact_identities SET path=NULL WHERE id=?", artifact_id)
    assert await resolve.execute(_thread_id="alpha-agent", artifact_id=artifact_id) == _refusal(artifact_id)
    assert await _comment(two_projects, "alpha-agent", artifact_id=artifact_id) == _refusal(artifact_id)
    _write("UPDATE artifact_identities SET external_id=? WHERE id=?", str(path), artifact_id)
    assert await resolve.execute(_thread_id="alpha-agent", artifact_id=artifact_id) == _refusal(artifact_id)


@pytest.mark.asyncio
async def test_another_projects_document_record_cannot_be_changed_or_given_away(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    identity = _identity(artifact_id)
    _reviewers("alpha-agent", "beta-agent")
    before = _records()

    for change in ({"description": "Changed"}, {"mark_verified": True}, {"hidden": True}, {"pinned": True}):
        result = await ArtifactUpdateTool().execute(artifact_id=artifact_id, _thread_id="alpha-agent", **change)
        assert result == _refusal(artifact_id), change
    handover = {**identity, "authority": "source-scope-conductor", "reason": "test"}
    assert await ArtifactRehomeTool().execute(
        **handover, new_owner_thread_id="alpha-agent", _thread_id="alpha-lead") == _refusal(identity["external_id"])
    assert await ArtifactReleaseTool().execute(
        **handover, _thread_id="alpha-lead") == _refusal(identity["external_id"])

    assert _records() == before


@pytest.mark.asyncio
async def test_another_projects_comments_cannot_be_changed_by_their_id(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    comment_id = json.loads(await _comment(two_projects, "beta-lead", artifact_id=artifact_id))["comment"]["id"]
    suggestion = await _suggestion(two_projects, "beta-lead", artifact_id)
    before = _records()

    for fields in ({"resolved": True}, {"acked": True}, {"body": "Changed"}, {"post_as_is": True}):
        assert await _update_comment(comment_id, **fields) == _refusal(comment_id), fields
    for fields in ({"decision": "accept"}, {"decision": "reject", "all_from_author": True}):
        assert await _update_comment(suggestion, **fields) == _refusal(suggestion), fields

    assert _records() == before
    assert _path.read_text().count("The first line.") == 1


@pytest.mark.asyncio
async def test_being_in_one_comment_thread_does_not_reach_the_authors_others(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    mine, other = [await _suggestion(two_projects, "beta-lead", artifact_id, quote)
                   for quote in ("The first line.", "The second line.")]
    _write("INSERT INTO doc_comment_tags(comment_id,agent_id,agent_name) VALUES (?,'alpha-agent','Alpha')", mine)

    assert "outside your scope" not in await _update_comment(mine, acked=True)
    assert await _update_comment(other, acked=True) == _refusal(other)
    assert await _update_comment(mine, decision="accept", all_from_author=True) == _refusal(mine)
    assert "The first line." in path.read_text()


@pytest.mark.asyncio
async def test_an_agent_that_changed_project_can_still_leave_a_comment_thread(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    mk_thread("beta-peer", project_id="beta")
    comment_id = json.loads(await _comment(two_projects, "beta-peer", artifact_id=artifact_id))["comment"]["id"]
    _write("UPDATE threads SET project_id='alpha' WHERE id='beta-peer'")

    assert json.loads(await _update_comment(comment_id, "beta-peer", leave=True)) == {
        "left": True, "comment_id": comment_id}


@pytest.mark.asyncio
async def test_a_reviewer_can_look_up_what_it_was_asked_to_review(two_projects, no_review_run):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    _reviewers("alpha-agent")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")
    create_request(person, reviewer="alpha-agent", note=None, client_id="key", artifact_id=artifact_id)

    found = json.loads(await ArtifactResolveTool(two_projects).execute(
        _thread_id="alpha-agent", artifact_id=artifact_id))
    changed = await ArtifactUpdateTool().execute(
        artifact_id=artifact_id, description="Changed", _thread_id="alpha-agent")

    assert found["found"] is True
    assert changed == _refusal(artifact_id)


async def _ask_as_the_person(_root, artifact_id):
    _reviewers("alpha-agent")
    mk_thread("alpha-chat", project_id="alpha")
    person = reviews.ReviewActor("user", "user-1", "alpha-chat", "user-1", "The person")
    create_request(person, reviewer="alpha-agent", note=None, client_id="key", artifact_id=artifact_id)


async def _ask_as_the_corsia_agent(root, artifact_id):
    asked = json.loads(await DocReviewRequestTool(root).execute(
        _thread_id="corsia-agent", reviewer="desk-agent", client_id="key", artifact_id=artifact_id))
    assert asked["request"]["reviewer_thread_id"] == "desk-agent"


@pytest.mark.asyncio
@pytest.mark.parametrize("ask, reviewer", [
    (_ask_as_the_person, "alpha-agent"), (_ask_as_the_corsia_agent, "desk-agent")])
async def test_a_review_opens_the_document_and_its_end_closes_it(
        two_projects, no_review_run, ask, reviewer):  # noqa: F811
    """The whole review through the tools: refused, asked, read, commented on, sent, refused again.

    An agent asks only agents in its own roster, so the CORSIA agent's reviewer here is in no project.
    """
    _path, artifact_id = await _document(two_projects)
    _corsia_agent()
    mk_thread("desk-agent")
    _reviewers("desk-agent")
    listed = DocCommentsListTool(two_projects)
    assert await listed.execute(_thread_id=reviewer, artifact_id=artifact_id) == _refusal(artifact_id)

    await ask(two_projects, artifact_id)
    opened = json.loads(await listed.execute(_thread_id=reviewer, artifact_id=artifact_id))
    commented = json.loads(await _comment(two_projects, reviewer, artifact_id=artifact_id))
    (request,) = _rows("SELECT id FROM doc_review_requests")
    # The review's own run sends with its request, which is what ends the review.
    await DocFeedbackSendTool(two_projects).execute(
        _thread_id=reviewer, artifact_id=artifact_id, _review_request_id=request["id"])

    assert opened["comments"] == [] and commented["comment"]["artifact_id"] == artifact_id
    (request,) = _rows("SELECT state FROM doc_review_requests")
    assert request["state"] == "submitted"
    assert await listed.execute(_thread_id=reviewer, artifact_id=artifact_id) == _refusal(artifact_id)
    assert await _comment(two_projects, reviewer, artifact_id=artifact_id) == _refusal(artifact_id)


@pytest.mark.asyncio
async def test_the_list_leaves_out_other_projects_documents_and_says_so(two_projects):  # noqa: F811
    _theirs, their_id = await _document(two_projects)
    _mine, my_id = await _document(two_projects, slug="alpha")
    team = two_projects / "shared" / "team.md"
    team_id = await _owned(two_projects, "beta-agent", team)

    listed = json.loads(await ArtifactListTool(two_projects).execute(_thread_id="alpha-agent", owned=False))

    assert {row["artifact_id"] for row in listed["rows"]} == {my_id, team_id}
    assert listed["total"] == 2 and listed["notice"] == LEFT_OUT_NOTICE
    assert their_id not in json.dumps(listed)


@pytest.mark.asyncio
async def test_an_owner_that_changed_project_can_only_hand_its_document_over(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    identity = _identity(artifact_id)
    _reviewers("beta-agent", "beta-lead")
    _write("UPDATE threads SET project_id='alpha' WHERE id='beta-agent'")

    listed = json.loads(await ArtifactListTool(two_projects).execute(_thread_id="beta-agent", owned=True))
    changed = await ArtifactUpdateTool().execute(
        artifact_id=artifact_id, description="Changed", _thread_id="beta-agent")
    handed = json.loads(await ArtifactRehomeTool().execute(
        **identity, new_owner_thread_id="beta-lead", authority="current-owner-handoff", reason="moved",
        _thread_id="beta-agent"))

    assert [row["artifact_id"] for row in listed["rows"]] == [artifact_id] and "notice" not in listed
    # The refusal names the one thing it can still do first, and the CORSIA agent after it.
    assert changed == _refusal(artifact_id).replace("Error: ", f"Error: {OWNER_ELSEWHERE} ")
    assert "Ask the CORSIA agent." in changed
    assert handed and models.get_artifact(artifact_id)["parent_thread_id"] == "beta-lead"


@pytest.mark.asyncio
async def test_another_projects_thread_cannot_have_its_documents_repaired(two_projects):  # noqa: F811
    await _document(two_projects)

    refused = await ArtifactReconcileTool().execute(thread_id="beta-agent", _thread_id="alpha-agent")
    own = await ArtifactReconcileTool().execute(thread_id="alpha-lead", _thread_id="alpha-agent")

    assert refused == _refusal("beta-agent")
    assert not own.startswith("Error")


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_the_corsia_agent_keeps_every_project_but_a_local_only_one(two_projects, local_only):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    _corsia_agent()
    if local_only:
        _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")

    resolved = await ArtifactResolveTool(two_projects).execute(_thread_id="corsia-agent", artifact_id=artifact_id)
    listed = json.loads(await ArtifactListTool(two_projects).execute(_thread_id="corsia-agent", owned=False))
    read = await _call("corsia-agent", "GET", f"/api/artifacts/{artifact_id}")

    assert ("Local only project `beta`" in resolved) is local_only
    assert ("Local only project `beta`" in read) is local_only
    assert (artifact_id in json.dumps(listed["rows"])) is not local_only
    assert ("notice" in listed) is local_only


@pytest.mark.asyncio
async def test_a_workspace_document_and_an_external_link_stay_open_to_every_project(two_projects):  # noqa: F811
    team_id = await _owned(two_projects, "beta-agent", two_projects / "shared" / "team.md")
    link = {"integration": "web", "type": "link", "external_id": "https://example.com/a"}
    models.register_artifact(**link, parent_thread_id="beta-agent")
    resolve = ArtifactResolveTool(two_projects)

    assert json.loads(await resolve.execute(_thread_id="alpha-agent", artifact_id=team_id))["found"] is True
    assert json.loads(await resolve.execute(_thread_id="alpha-agent", **link))["found"] is True
    updated = await ArtifactUpdateTool().execute(
        artifact_id=team_id, description="Handbook", _thread_id="alpha-agent")
    assert "outside your scope" not in updated


@pytest.mark.asyncio
async def test_a_workspace_file_outside_the_shared_folder_stays_open_to_a_project(two_projects):  # noqa: F811
    guide = two_projects / "context" / "GUIDE.md"
    guide.parent.mkdir(exist_ok=True)
    guide.write_text("The first line.\nThe second line.\n")
    guide_id = await _owned(two_projects, "beta-agent", guide)

    suggested = await _suggestion(two_projects, "alpha-lead", guide_id)
    by_api = await _call("alpha-lead", "GET", f"/api/artifacts/{guide_id}")

    assert suggested and "outside your scope" not in by_api


# --- the routes a conductor reaches through corsia_api ---------------------------------------------


def _corsia_agent():
    mk_thread("corsia-agent")
    db = get_db()
    try:
        assert set_corsia_agent("corsia-agent", db=db)
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_lead_is_refused_every_document_route_for_another_project(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    comment_id = json.loads(await _comment(two_projects, "beta-lead", artifact_id=artifact_id))["comment"]["id"]
    identity = _identity(artifact_id)
    mine, my_id = await _document(two_projects, slug="alpha")
    external_id = identity["external_id"]
    item = f"/api/artifacts/{artifact_id}"
    handover = {**identity, "actor_thread_id": "alpha-lead", "authority": "source-scope-conductor", "reason": "test"}
    before = _records()

    calls = [
        ("GET", item, None, None, artifact_id),
        ("GET", f"{item}/comments", None, None, artifact_id),
        ("GET", f"{item}/reviews", None, None, artifact_id),
        ("GET", f"/api/attention/{artifact_id}/review", None, None, artifact_id),
        ("GET", f"/api/email-drafts/{artifact_id}/context", None, None, artifact_id),
        ("GET", "/api/artifacts/resolve", {"path": str(path)}, None, path),
        ("GET", "/api/artifacts/resolve", identity, None, external_id),
        ("GET", "/api/projects/beta/artifacts", None, None, "beta"),
        ("GET", "/api/threads/beta-agent/artifacts", None, None, "beta-agent"),
        ("GET", "/api/threads/beta-agent/artifacts/reconcile", None, None, "beta-agent"),
        ("POST", "/api/threads/beta-agent/artifacts/reconcile", None, {}, "beta-agent"),
        ("PATCH", item, None, {"description": "Changed"}, artifact_id),
        ("PATCH", f"{item}/pinned", None, {"thread_id": "alpha-lead", "pinned": True}, artifact_id),
        ("PATCH", f"{item}/keep", None, {"thread_id": "alpha-lead"}, artifact_id),
        ("POST", f"{item}/verify", None, {}, artifact_id),
        ("POST", f"{item}/comments/dismiss-all", None, {}, artifact_id),
        ("POST", f"{item}/relocate", None,
         {"thread_id": "alpha-lead", "target_path": str(mine.with_name("taken.md"))}, artifact_id),
        ("POST", f"/api/artifacts/{my_id}/relocate", None,
         {"thread_id": "alpha-lead", "target_path": str(path.with_name("into.md"))}, path.with_name("into.md")),
        ("POST", "/api/artifacts/register", None, {**identity, "parent_thread_id": "alpha-lead"}, None),
        ("POST", "/api/artifacts/rehome", None, {**handover, "new_owner_thread_id": "alpha-agent"}, external_id),
        ("POST", "/api/artifacts/release", None, handover, external_id),
        ("PATCH", f"/api/comments/{comment_id}", None, {"resolved": True}, comment_id),
    ]
    for method, route, query, body, named in calls:
        result = await _call("alpha-lead", method, route, query=query, body=body)
        expected = f"`{named}` {REFUSED}" if named else REFUSED
        assert result.startswith("Error: ") and result.endswith(expected), (method, route, result[:300])
        assert ".." not in result[-4:]

    assert _records() == before
    assert path.exists() and mine.exists()


@pytest.mark.asyncio
async def test_a_name_in_the_body_does_not_stand_in_for_the_one_in_the_query(two_projects):  # noqa: F811
    path, artifact_id = await _document(two_projects)
    mine, my_id = await _document(two_projects, slug="alpha")
    theirs, ours = _identity(artifact_id), _identity(my_id)

    for query, body, named in (
        ({"path": str(path)}, {"path": str(mine)}, path),
        (theirs, ours, theirs["external_id"]),
        ({"path": str(mine)}, {"path": str(path)}, path),
    ):
        result = await _call("alpha-lead", "GET", "/api/artifacts/resolve", query=query, body=body)
        assert result == f"Error: `{named}` {REFUSED}", (query, body, result[:300])

    own = await _call("alpha-lead", "GET", "/api/artifacts/resolve", query={"path": str(mine)}, body=ours)
    assert json.loads(own)["data"]["found"] is True


@pytest.mark.asyncio
async def test_the_agent_comment_routes_hold_a_lead_to_its_project_and_say_what_to_do(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    comment_id = json.loads(await _comment(two_projects, "beta-lead", artifact_id=artifact_id))["comment"]["id"]
    suggestion = await _suggestion(two_projects, "beta-lead", artifact_id)
    before, base = _records(), "/api/delegation/docs"

    calls = [
        ("POST", f"{base}/comments", {"artifact_id": artifact_id, "quote": "The first line.", "body": "No"}, artifact_id),
        ("POST", f"{base}/comments", {"parent_id": comment_id, "body": "No"}, comment_id),
        ("POST", f"{base}/feedback/submit", {"artifact_id": artifact_id}, artifact_id),
        ("PATCH", f"{base}/comments/{comment_id}", {"resolved": True}, comment_id),
        ("PATCH", f"{base}/comments/{comment_id}", {"post_as_is": True}, comment_id),
        ("PATCH", f"{base}/comments/{suggestion}", {"decision": "accept"}, suggestion),
    ]
    for method, route, body, named in calls:
        result = json.loads(await _call("alpha-lead", method, route, body=body))
        assert (result["status"], result.get("remedy")) == (403, f"`{named}` {REFUSED}"), (method, route, result)

    assert _records() == before


@pytest.mark.asyncio
async def test_a_lead_keeps_its_own_projects_documents_through_corsia_api(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    comment_id = json.loads(await _comment(two_projects, "beta-agent", artifact_id=artifact_id))["comment"]["id"]

    for method, route, body in (
        ("GET", f"/api/artifacts/{artifact_id}", None),
        ("GET", f"/api/artifacts/{artifact_id}/comments", None),
        ("GET", "/api/projects/beta/artifacts", None),
        ("GET", "/api/threads/beta-agent/artifacts", None),
        ("PATCH", f"/api/artifacts/{artifact_id}", {"description": "Changed"}),
        ("POST", "/api/delegation/docs/comments", {"parent_id": comment_id, "body": "Noted."}),
    ):
        result = json.loads(await _call("beta-lead", method, route, body=body))
        assert result["status"] == 200, (method, route, result)


@pytest.mark.asyncio
async def test_another_persons_document_is_not_found_rather_than_named(two_projects):  # noqa: F811
    _path, artifact_id = await _document(two_projects)
    _write("INSERT INTO users(id,password_hash,created_at,password_changed_at) VALUES ('user-2','x','t','t')")
    _write("UPDATE threads SET user_id='user-2' WHERE id='beta-agent'")

    result = json.loads(await _call("alpha-lead", "GET", f"/api/artifacts/{artifact_id}"))

    assert result["status"] == 404 and "beta" not in json.dumps(result)


#: Document ids these routes take, held by a later change to the file routes.
_FILE_ROUTES = {"/api/files/revision"}


def test_every_route_that_takes_a_document_asks_the_project_question():
    """A new route that names a document is covered by its path, or this fails."""
    from main import app

    uncovered = set()
    for route in registered_routes(app):
        dependant = getattr(route, "dependant", None)
        if dependant is None or route_class(route) != "open" or not route.path.startswith("/api/"):
            continue
        names = {field.name for field in (*dependant.path_params, *dependant.query_params)}
        for field in dependant.body_params:
            names |= set(getattr(field.field_info.annotation, "model_fields", {}))
        if "artifact_id" in names and not (
            names_a_document(route.path) or route.path.startswith("/api/delegation/docs/")
        ):
            uncovered.add(route.path)

    assert uncovered == _FILE_ROUTES
