"""``corsia_api``'s comment and review reads leave out what the agent's own comment list leaves out."""

from __future__ import annotations

import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401
from test_comment_action_visibility import (  # noqa: F401
    NOT_SHOWN, QUOTE, WORDS, _comment, _models, _noted, _row, _set, scene,
)
from tools.conductor_api_words import READS
from tools.corsia_api import CorsiaApiTool

COMMENTS = "/api/artifacts/{artifact_id}/comments"
REVIEWS = "/api/artifacts/{artifact_id}/reviews"


@pytest.fixture
async def lead(scene):  # noqa: F811
    """The scene's cloud owner as the CORSIA agent, a hidden comment and a hidden agent's review request."""
    from infra.conductor import set_scope_coordinator
    from infra.database import get_db, write_transaction

    owner, writer, doc = scene  # noqa: F811
    comment_id = await _noted(writer, doc)
    artifact_id = _row(comment_id)["artifact_id"]
    db = get_db()
    try:
        user_id = db.execute("SELECT user_id FROM threads WHERE id=?", (owner,)).fetchone()["user_id"]
        with write_transaction(db, scope="test_lead") as connection:
            assert set_scope_coordinator("workspace", owner, db=connection)
            for requester, kind, reviewer, note in (
                (writer, "agent", owner, WORDS), (user_id, "user", writer, "The person's note"),
            ):
                connection.execute(
                    "INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,"
                    "reviewer_thread_id,note,client_ids,state,state_changed_at,created_at)"
                    " VALUES (?,?,?,?,?,?,'[]','forked','2026-01-01','2026-01-01')",
                    (f"{kind}-{artifact_id}", artifact_id, kind, requester, reviewer, note))
    finally:
        db.close()
    yield owner, writer, artifact_id, comment_id
    db = get_db()
    try:
        with write_transaction(db, scope="test_lead_done") as connection:
            set_scope_coordinator("workspace", None, db=connection)
    finally:
        db.close()


async def _agent(thread_id: str, template: str, artifact_id: str, **run) -> dict:
    result = json.loads(await CorsiaApiTool().execute(
        "GET", template.format(artifact_id=artifact_id), _thread_id=thread_id, **run))
    assert result["status"] == 200, result
    return result["data"]


def _person(client, template: str, artifact_id: str) -> dict:
    from tools.conductor_api_policy import safe_response

    response = client.get(f"{template.format(artifact_id=artifact_id)}?token={_OWNER}")
    assert response.status_code == 200, response.text
    return safe_response(response.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [COMMENTS, REVIEWS])
async def test_a_cloud_lead_gets_no_hidden_words_and_the_person_gets_them_all(integration_client, lead, template):
    owner, _writer, artifact_id, _comment_id = lead

    person = _person(integration_client, template, artifact_id)
    cloud = await _agent(owner, template, artifact_id)
    _set(owner, model="local/model")
    local = await _agent(owner, template, artifact_id)

    assert WORDS in json.dumps(person)
    assert WORDS not in json.dumps(cloud)
    assert local == person


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [COMMENTS, REVIEWS])
async def test_a_run_that_names_a_cloud_model_gets_no_hidden_words(lead, template):
    owner, _writer, artifact_id, _comment_id = lead
    _set(owner, model="local/model")

    assert WORDS not in json.dumps(await _agent(owner, template, artifact_id, _reader_model="cloud/model"))
    assert WORDS not in json.dumps(await _agent(owner, template, artifact_id, _reader_model=None))
    assert WORDS in json.dumps(await _agent(owner, template, artifact_id, _reader_model="local/model"))


@pytest.mark.asyncio
async def test_a_visible_reply_keeps_its_place_under_a_hidden_first_comment(integration_client, lead):
    owner, _writer, artifact_id, comment_id = lead
    other = _mk_thread(integration_client, _OWNER, title="Other")
    _set(other, model="local/model")
    assert (await _agent(owner, COMMENTS, artifact_id))["comments"] == []
    assert not (await _comment(other, parent_id=comment_id, body="Seen by all")).startswith("Error")

    [thread] = (await _agent(owner, COMMENTS, artifact_id))["comments"]

    assert (thread["id"], thread["body"], thread["author"]) == (comment_id, NOT_SHOWN, NOT_SHOWN)
    assert [reply["body"] for reply in thread["replies"]] == ["Seen by all"]


@pytest.mark.asyncio
async def test_a_review_row_loses_only_the_hidden_agents_note(integration_client, lead):
    owner, _writer, artifact_id, _comment_id = lead
    person = {row["id"]: row for row in _person(integration_client, REVIEWS, artifact_id)["reviews"]}

    read = {row["id"]: row for row in (await _agent(owner, REVIEWS, artifact_id))["reviews"]}

    hidden = f"agent-{artifact_id}"
    assert read == {**person, hidden: {**person[hidden], "note": NOT_SHOWN}}


@pytest.mark.asyncio
async def test_an_agent_is_refused_the_persons_comment_update_by_name(lead):
    owner, _writer, _artifact_id, comment_id = lead

    result = await CorsiaApiTool().execute(
        "PATCH", f"/api/comments/{comment_id}", body={"resolved": True}, _thread_id=owner)

    assert "off-limits" in result and "records the person as actor" in result
    assert not _row(comment_id)["resolved"]


#: Open reads whose path names comments, reviews or feedback and that hold no agent's comment words to withhold,
#: or are ruled on elsewhere.
RULED_OUT = {
    "/api/doc-feedback/delivery-preference",  # a setting
    "/api/doc-feedback/thread/{thread_id}",  # not part of this check
}


def test_every_open_comment_and_review_read_is_guarded():
    """A new read of comments or reviews that agents can call must be added to ``READS``, or ruled out here."""
    from main import app
    from tools.conductor_api_policy import registered_routes, route_class

    found = {route.path for route in registered_routes(app)
             if any(word in getattr(route, "path", "") for word in ("comment", "review", "feedback"))
             and "GET" in (getattr(route, "methods", None) or ()) and route_class(route) == "open"}
    assert found - RULED_OUT == {path for path in READS if "comment" in path or "review" in path}
    assert {COMMENTS, REVIEWS} <= found and RULED_OUT <= found
