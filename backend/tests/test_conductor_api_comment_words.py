"""``corsia_api``'s comment and review reads leave out what the agent's own comment list leaves out."""

from __future__ import annotations

import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401
from test_comment_action_visibility import (  # noqa: F401
    NOT_SHOWN, QUOTE, WORDS, _comment, _models, _noted, _row, _set, scene,
)
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_PROJECT
from tools.conductor_api_words import READS
from tools.corsia_api import CorsiaApiTool

COMMENTS = "/api/artifacts/{artifact_id}/comments"
REVIEWS = "/api/artifacts/{artifact_id}/reviews"
TITLE, JOB = "Zebra title", "Zebra job"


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


@pytest.fixture
def make_project(lead):
    """Create projects for one test; its chats leave them and they are deleted afterwards."""
    from infra.database import get_db, write_transaction

    def run(*statements: tuple[str, tuple]) -> None:
        db = get_db()
        try:
            with write_transaction(db, scope="test_project") as connection:
                for sql, values in statements:
                    connection.execute(sql, values)
        finally:
            db.close()

    made = []

    def make(project_id: str, *, local_only: bool = False, lead: str | None = None) -> None:
        made.append(project_id)
        run(("INSERT INTO projects(id,name,conductor_thread_id,created_at,updated_at) VALUES (?,?,?,'t','t')",
             (project_id, project_id, lead)),
            ("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,?)",
             (project_id, int(local_only))))

    yield make
    for project_id in made:
        run(("UPDATE threads SET project_id=NULL WHERE project_id=?", (project_id,)),
            ("DELETE FROM project_inference_policies WHERE project_id=?", (project_id,)),
            ("DELETE FROM projects WHERE id=?", (project_id,)))


def _names(answer: dict) -> set[tuple[str, str]]:
    return {(row["requester_name"], row["reviewer_name"]) for row in answer["reviews"]}


@pytest.mark.asyncio
async def test_a_review_row_names_a_project_chat_as_the_chat_list_does(integration_client, lead, make_project):
    owner, writer, artifact_id, _comment_id = lead
    make_project("named-local", local_only=True)
    _set(writer, title=TITLE, local_only=0, project_id="named-local")
    person = _person(integration_client, REVIEWS, artifact_id)

    cloud = await _agent(owner, REVIEWS, artifact_id)

    assert {TITLE} < {name for pair in _names(person) for name in pair}
    assert TITLE not in json.dumps(cloud)
    changed = {"note", "requester_name", "reviewer_name"}
    assert [{key: row[key] for key in row.keys() - changed} for row in cloud["reviews"]] == [
        {key: row[key] for key in row.keys() - changed} for row in person["reviews"]]
    by_id = {row["id"]: row for row in cloud["reviews"]}
    assert by_id[f"agent-{artifact_id}"]["requester_name"] == WITHHELD_LOCAL_ONLY
    assert by_id[f"user-{artifact_id}"]["reviewer_name"] == WITHHELD_LOCAL_ONLY
    _set(owner, local_only=1, model="local/model")
    assert _names(await _agent(owner, REVIEWS, artifact_id)) == _names(person)


@pytest.mark.asyncio
async def test_the_agents_offered_beside_a_document_are_named_as_the_chat_list_does(
    integration_client, lead, make_project,
):
    owner, writer, artifact_id, _comment_id = lead
    make_project("offered-local", local_only=True)
    viewer = _mk_thread(integration_client, _OWNER, title="Viewer")
    _set(viewer, project_id="offered-local", model="local/model")
    _set(writer, title=TITLE, model="", local_only=0, project_id="offered-local", agent_enabled=1,
         agent_responsibility=JOB)
    template = f"{REVIEWS}?thread_id={viewer}"
    person = integration_client.get(f"{template.format(artifact_id=artifact_id)}&token={_OWNER}").json()

    cloud = await _agent(owner, REVIEWS, artifact_id, query={"thread_id": viewer})

    for offered in ("reviewers", "taggable_agents"):
        [shown] = [row for row in person[offered] if row["id"] == writer]
        assert (shown["name"], shown["responsibility"]) == (TITLE, JOB)
        assert cloud[offered] == [
            {**row, "name": WITHHELD_LOCAL_ONLY, "responsibility": WITHHELD_LOCAL_ONLY}
            if row["id"] == writer else row for row in person[offered]]


@pytest.mark.asyncio
async def test_a_project_lead_gets_names_from_its_own_project_only(integration_client, lead, make_project):
    from infra.conductor import set_scope_coordinator
    from infra.database import get_db, write_transaction

    owner, writer, artifact_id, _comment_id = lead
    db = get_db()
    try:
        with write_transaction(db, scope="test_project_lead") as connection:
            set_scope_coordinator("workspace", None, db=connection)
    finally:
        db.close()
    make_project("own", lead=owner)
    make_project("other")
    _set(owner, title="Lead", project_id="own")
    _set(writer, title=TITLE, local_only=0, project_id="other")

    outside = _names(await _agent(owner, REVIEWS, artifact_id))
    _set(writer, project_id="own")
    inside = _names(await _agent(owner, REVIEWS, artifact_id))

    assert (WITHHELD_PROJECT, "Lead") in outside and TITLE not in json.dumps(sorted(outside))
    assert (TITLE, "Lead") in inside
    assert inside == _names(_person(integration_client, REVIEWS, artifact_id))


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
