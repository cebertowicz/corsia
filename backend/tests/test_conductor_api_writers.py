"""Words one chat wrote on a row or an answer that is otherwise another's, or no chat's.

The scene and the calls are ``test_conductor_api_words``'s: real routes, a real registry, the real tool.
"""
from __future__ import annotations

import json
import re

import pytest

from infra.database import get_db
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from plans import service, user_ask
from tests.auth_fixtures import OWNER_USER as USER
from tests.test_conductor_api_words import (  # noqa: F401 - the scene fixture and its helpers
    _agent, _app_routes, _cloud_off, _document, _paths, _person, _shape, scene, workspace,
)
from tools import conductor_api_words

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

QUEUE = ("/api/attention/queue", {"view": "activity"})


def _mark(db, how: str) -> str:
    """Withhold the sealed chat's words, by its project or by its own mark; the words that stand in."""
    if how == "project":
        _cloud_off(db)
        return WITHHELD_LOCAL_ONLY
    db.execute("UPDATE threads SET local_only=1 WHERE id='sealed'")
    db.commit()
    return WITHHELD_LOCAL_ONLY_CHAT


def _row(answer: dict, key: str) -> dict:
    [row] = [row for row in answer["items"] if row["key"] == key]
    return row


def _ask(db, thread_kind: str, owner: str, document: str, reason: str) -> str:
    """An open review request on a document, placed directly: a second one is refused today, older ones are read."""
    from plans import holds

    plan = service.ensure_plan(thread_kind, owner, db=db).id
    node = service.add_node(plan, kind="task", title=reason, acceptance_criteria="Read", db=db).id
    db.commit()
    user_ask.attach(db, node, document, actor_id=owner, provenance="test.words")
    holds.place_hold(node, kind="blocked", reason_key="review", reason=reason, owner_kind="user", owner_id=document,
                     expected_revision=service.get_node(node, db=db).revision, actor_id=owner,
                     provenance="test.words", db=db)
    db.commit()
    return node


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["project", "chat"])
@pytest.mark.parametrize("side", ["later", "today"])
async def test_a_readable_row_loses_only_the_reasons_a_withheld_chat_wrote(scene, how, side):
    db, key = scene["db"], f"task:{scene['errand']}"
    db.execute("INSERT INTO activity_ranks(user_id,scope,item_key,position,reason,ranked_by,ranked_at)"
               " VALUES (?,'workspace',?,0,'SEALED rank','sealed','2026-01-01T00:00:00+00:00')", (USER, key))
    if side == "today":
        db.execute("INSERT INTO ask_places(user_id,ask_key,lead_place,lead_reason,lead_id,lead_set_at)"
                   " VALUES (?,?,'today','SEALED note','sealed','2026-01-01T00:00:00+00:00')", (USER, key))
    db.commit()
    before = _row(_person(*QUEUE), key)
    assert before["rank"]["reason"] == "SEALED rank" and "PLAIN errand" in json.dumps(before)
    words = _mark(db, how)
    expected = {**before, "rank": {**before["rank"], "reason": words}}
    if side == "today":
        assert (before["place_reason"]["note"], before["place_reason"]["name"]) == ("SEALED note", "SEALED chat")
        expected["place_reason"] = {**before["place_reason"], "note": words, "name": words}
    assert _row(await _agent("agent", *QUEUE), key) == expected
    assert _row(_person(*QUEUE), key) == before


@pytest.mark.asyncio
async def test_a_review_another_chat_set_aside_loses_that_chats_name(scene):
    """Two chats ask about one document; the readable one asked last, the withheld one moved its work to Later."""
    db = scene["db"]
    shared = _document(db, scene["root"], "plain", "alpha", "both.md", "PLAIN both")
    parked = _ask(db, "thread", "sealed", shared, "SEALED look")
    _ask(db, "thread", "plain", shared, "PLAIN look")
    db.execute("UPDATE plan_nodes SET later=1 WHERE id=?", (parked,))
    db.commit()
    before = _row(_person(*QUEUE), f"review:{shared}")
    assert (before["title"], before["place_reason"]["note"]) == ("PLAIN look", "SEALED chat")
    words = _mark(db, "chat")
    assert _row(await _agent("agent", *QUEUE), f"review:{shared}") == {
        **before, "place_reason": {**before["place_reason"], "note": words}}


@pytest.mark.asyncio
async def test_a_withheld_projects_own_plan_asks_without_a_chat_to_name(scene):
    db = scene["db"]
    shared = _document(db, scene["root"], "plain", "alpha", "project.md", "PLAIN project")
    _ask(db, "project_scope", "beta", shared, "SEALED project asks")
    before = _row(_person(*QUEUE), f"review:{shared}")
    assert before["title"] == "SEALED project asks" and before["source"]["thread_id"] is None
    _cloud_off(db)
    after = _row(await _agent("agent", *QUEUE), f"review:{shared}")
    assert "SEALED" not in json.dumps(after) and after["title"] == WITHHELD_LOCAL_ONLY
    assert _shape(after) == _shape(before)


#: Everything an agent may write in the metadata of an item it registers.
WRITTEN = {"requested_action": "SEALED action", "evidence": "SEALED evidence", "confidence": "SEALED confidence",
           "urgency": "SEALED urgency", "subtype": "SEALED subtype", "disposition_outcome": "SEALED outcome"}


def _register(db, type_: str, owner: str = "sealed") -> str:
    from registry import artifact_record, attention, models

    identity = {"integration": "local", "type": type_, "external_id": f"items/{type_}-{owner}"}
    models.register_artifact(**identity, parent_thread_id=owner, title="SEALED item", metadata=WRITTEN, db=db)
    artifact_record.subscribe_parent_chain(identity, "agent", db=db)
    artifact_id = artifact_record.identity_row_for(identity["external_id"], db=db)["id"]
    attention.raise_attention(artifact_id, db=db)
    db.commit()
    return artifact_id


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["project", "chat"])
async def test_a_review_profiles_answer_loses_the_items_own_words(scene, how):
    db = scene["db"]
    artifact_id = _register(db, "user-raise")
    call = (f"/api/attention/{artifact_id}/review", {})
    before = _person(*call)
    assert before["fresh_context"]["artifact_snapshot"]["evidence"] == "SEALED evidence"
    words = _mark(db, how)
    after = await _agent("agent", *call)
    assert "SEALED" not in json.dumps(after) and words in json.dumps(after)
    assert _shape(after) == _shape(before)
    snapshots = {"fresh_context": {**before["fresh_context"], "artifact_snapshot": None}}
    assert {**after, "fresh_context": {**after["fresh_context"], "artifact_snapshot": None}} == {**before, **snapshots}
    assert _person(*call) == before
    readable = (f"/api/attention/{_register(db, 'user-raise', owner='plain')}/review", {})
    assert await _agent("agent", *readable) == _person(*readable)


@pytest.mark.asyncio
@pytest.mark.parametrize("path,query", [("/api/attention/raised", {}),
                                        ("/api/attention/rollup", {"parent_thread_id": "agent"})])
async def test_a_withheld_raised_row_loses_what_its_metadata_says(scene, path, query):
    _register(scene["db"], "note")
    assert all(text in json.dumps(_person(path, query)) for key, text in WRITTEN.items() if key != "evidence")
    _cloud_off(scene["db"])
    answer = await _agent("agent", path, query)
    assert "SEALED" not in json.dumps(answer) and "note" in {row["type"] for row in answer["items"]}


#: Settings, with one row for each project or for each of its repositories.
SETTINGS = {"projects", "project_inference_policies", "project_repo_policies"}


def test_withholding_scans_no_table_that_grows_with_use(scene):
    """Each read it adds is bounded by the answer, by what is waiting now, or by the number of projects."""
    db = scene["db"]
    routes = {route.path: route for route in _app_routes()}
    _cloud_off(db)
    calls = {**_paths(scene), "/api/attention/{artifact_id}/review": (
        f"/api/attention/{_register(db, 'user-raise')}/review", {})}
    scans = set()
    for name, (path, query) in calls.items():
        template, answer, statements = name.partition(" (")[0], _person(path, query), []
        connection = get_db()
        connection.set_trace_callback(statements.append)
        try:
            _, matched = routes[template].matches({"type": "http", "method": "GET", "path": path, "root_path": ""})
            conductor_api_words.READS[template](
                conductor_api_words._Reader("agent", matched["path_params"], connection), answer)
            connection.set_trace_callback(None)
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for statement in statements:
                if re.match(r"\s*(SELECT|WITH)", statement):
                    for step in connection.execute(f"EXPLAIN QUERY PLAN {statement}"):
                        found = re.match(r"SCAN (\w+)", step[3])
                        named = {found[1], *re.findall(rf"\b(\w+) (?:AS )?{found[1]}\b", statement)} if found else set()
                        if named & (tables - SETTINGS):
                            scans.add((template, step[3], " ".join(statement.split())[:150]))
        finally:
            connection.close()
    assert scans == set()
