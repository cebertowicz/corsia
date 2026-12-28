"""An agent acts by id only on the comments its own list shows it."""

from __future__ import annotations

import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _patch, _post, _registrable_roots, doc  # noqa: F401
from test_comment_writer_turn import _frame, _fresh_turns, _line, _wake, driven  # noqa: F401
from test_doc_suggestions import QUOTE, _own_in_folder, _row, _suggest, _tool_decide, _user_decide

WORDS = "Words from the writer"
NOT_FOUND = "Error: Comment not found"
NOT_SHOWN = "(not shown: this agent is Local only)"


def _set(thread_id: str, **fields) -> None:
    from infra.database import get_db, write_transaction

    db = get_db()
    try:
        with write_transaction(db, scope="test_set_thread") as connection:
            connection.execute(
                f"UPDATE threads SET {','.join(f'{name}=?' for name in fields)} WHERE id=?",
                (*fields.values(), thread_id))
    finally:
        db.close()


def _replies(root_id: str) -> list[str]:
    from infra.database import get_db

    db = get_db()
    try:
        return [row["body"] for row in db.execute(
            "SELECT body FROM doc_comments WHERE parent_id=? ORDER BY created_at,id", (root_id,))]
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _models(monkeypatch):
    from infra import local_only, send_target

    monkeypatch.setattr(send_target, "model_admission", lambda *_a, **_kw: "run")
    monkeypatch.setattr(local_only, "_is_cloud", lambda value, **_kw: not str(value).startswith("local/"))


@pytest.fixture
async def scene(integration_client, doc, _registrable_roots):  # noqa: F811
    """A document whose owner runs on a cloud model, and a Local only writer."""
    owner, moved = await _own_in_folder(integration_client, doc)
    writer = _mk_thread(integration_client, _OWNER, title="Writer")
    _set(owner, model="cloud/model")
    _set(writer, model="local/model", local_only=1)
    return owner, writer, moved


async def _update(thread_id: str, comment_id: str, **fields) -> str:
    from tools.documents import DocCommentUpdateTool

    return await DocCommentUpdateTool().execute(comment_id=comment_id, _thread_id=thread_id, **fields)


async def _comment(thread_id: str, **fields) -> str:
    from tools.documents import DocCommentCreateTool

    return await DocCommentCreateTool().execute(_thread_id=thread_id, **fields)


async def _noted(writer: str, doc) -> str:  # noqa: F811
    return json.loads(await _comment(writer, doc_path=str(doc), quote=QUOTE, body=WORDS))["comment"]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["accept", "reject"])
@pytest.mark.parametrize("scope", ["one", "all_from_author"])
async def test_a_suggestion_the_list_leaves_out_is_not_decided(integration_client, scene, decision, scope):  # noqa: F811
    owner, writer, doc = scene
    suggestion = await _suggest(writer, doc, replacement=WORDS)
    before = doc.read_text()
    fields = {"decision": decision, **({"all_from_author": True} if scope == "all_from_author" else {})}

    tool = await _update(owner, suggestion["id"], **fields)
    route = _patch(integration_client, _OWNER, suggestion["id"], as_session_id=owner, **fields)

    assert tool == NOT_FOUND
    assert route.status_code == 404 and WORDS not in route.text
    assert doc.read_text() == before
    assert _row(suggestion["id"])["decision"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [None, "cloud/model"])
async def test_an_owner_on_a_local_model_decides_until_it_is_moving_to_a_cloud_one(scene, pending):  # noqa: F811
    owner, writer, doc = scene
    _set(owner, model="local/model", pending_model=pending)
    suggestion = await _suggest(writer, doc, replacement=WORDS)

    result = await _tool_decide(owner, suggestion["id"], "accept")

    assert (WORDS in doc.read_text()) is (pending is None)
    assert (result == NOT_FOUND) is (pending is not None)


@pytest.mark.asyncio
async def test_the_person_still_decides_it(integration_client, scene):  # noqa: F811
    _owner, writer, doc = scene
    suggestion = await _suggest(writer, doc, replacement=WORDS)

    decided = _user_decide(integration_client, suggestion["id"], "accept")

    assert decided.status_code == 200, decided.text
    assert WORDS in doc.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{"resolved": True}, {"acked": True}, {"resolved": True, "acked": True}])
async def test_a_comment_the_list_leaves_out_is_not_changed(integration_client, scene, fields):  # noqa: F811
    owner, writer, doc = scene
    comment_id = await _noted(writer, doc)

    tool = await _update(owner, comment_id, **fields)
    route = _patch(integration_client, _OWNER, comment_id, as_session_id=owner, **fields)

    assert tool == NOT_FOUND
    assert route.status_code == 404 and WORDS not in route.text
    row = _row(comment_id)
    assert not row["resolved"] and not row.get("acknowledged_by")


@pytest.mark.asyncio
async def test_a_comment_the_list_leaves_out_takes_no_reply(integration_client, scene):  # noqa: F811
    owner, writer, doc = scene
    comment_id = await _noted(writer, doc)

    tool = await _comment(owner, parent_id=comment_id, body="An answer")
    route = _post(integration_client, _OWNER, parent_id=comment_id, body="An answer", as_session_id=owner)

    assert tool.startswith("Error") and WORDS not in tool
    assert route.status_code == 404
    assert _replies(comment_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["comment", "suggestion", "reply"])
async def test_an_id_already_used_does_not_answer_with_a_comment_the_list_leaves_out(
    integration_client, scene, kind,  # noqa: F811
):
    owner, writer, doc = scene
    _set(owner, title="Writer")
    root = json.loads(await _comment(owner, doc_path=str(doc), quote=QUOTE, body="A question"))["comment"]["id"]
    place = {"parent_id": root} if kind == "reply" else {"doc_path": str(doc), "quote": QUOTE}
    text, used = "replacement" if kind == "suggestion" else "body", f"used-{writer}"
    first = json.loads(await _comment(writer, client_id=used, **place, **{text: WORDS}))["comment"]
    assert first["id"] == used

    tool = await _comment(owner, client_id=used, **place, **{text: "Mine"})
    route = _post(integration_client, _OWNER, client_id=used, as_session_id=owner, **place, **{text: "Mine"})
    _set(owner, model="local/model")
    shown = await _comment(owner, client_id=used, **place, **{text: "Mine"})

    assert tool == NOT_FOUND
    assert route.status_code == 404 and WORDS not in route.text
    assert json.loads(shown)["comment"]["id"] == used


@pytest.mark.asyncio
async def test_a_thread_the_list_shows_for_its_replies_is_answered_without_the_first_comments_words(
    integration_client, scene,  # noqa: F811
):
    owner, writer, doc = scene
    comment_id = await _noted(writer, doc)
    other = _mk_thread(integration_client, _OWNER, title="Other")
    _set(other, model="local/model")
    assert not (await _comment(other, parent_id=comment_id, body="Seen by all")).startswith("Error")

    answered = await _comment(owner, parent_id=comment_id, body="An answer")
    acknowledged = await _update(owner, comment_id, acked=True)

    assert json.loads(answered)["comment"]["body"] == "An answer"
    assert json.loads(acknowledged)["comment"]["body"] == NOT_SHOWN
    assert WORDS not in answered + acknowledged


@pytest.mark.asyncio
async def test_a_suggestion_shown_only_for_its_replies_is_not_decided(integration_client, scene):  # noqa: F811
    owner, writer, doc = scene
    suggestion = await _suggest(writer, doc, replacement=WORDS)
    other = _mk_thread(integration_client, _OWNER, title="Other")
    _set(other, model="local/model")
    assert not (await _comment(other, parent_id=suggestion["id"], body="Seen by all")).startswith("Error")

    assert await _tool_decide(owner, suggestion["id"], "accept") == NOT_FOUND
    assert WORDS not in doc.read_text()


@pytest.mark.asyncio
async def test_an_overlap_names_only_a_suggestion_the_agent_is_shown(integration_client, scene):  # noqa: F811
    owner, writer, doc = scene
    suggestion = await _suggest(writer, doc, replacement=WORDS)

    hidden = await _comment(owner, doc_path=str(doc), quote="tail sentence anchors", replacement="x")
    _set(owner, model="local/model")
    shown = await _comment(owner, doc_path=str(doc), quote="tail sentence anchors", replacement="x")

    assert hidden == "Error: This overlaps an open suggestion. Wait until it is accepted or rejected."
    assert suggestion["id"] in shown and "by Writer" in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("write", [{"decision": "accept"}, {"resolved": True}])
async def test_a_saved_write_is_checked_again_when_it_posts(
    scene, driven, write,  # noqa: F811
):
    owner, writer, doc = scene
    _set(owner, model="local/model")
    target = (await _suggest(writer, doc, replacement=WORDS))["id"] if "decision" in write else await _noted(writer, doc)
    page = object()
    await _frame(page, target, True)
    assert (await _update(owner, target, **write)).startswith("Saved, 1st in line")
    await _frame(page, target, False)
    _set(owner, model="cloud/model")

    result = await _update(owner, target, post_as_is=True)

    assert result == NOT_FOUND
    row = _row(target)
    assert row["decision"] is None and not row["resolved"]
    assert WORDS not in doc.read_text()


@pytest.mark.asyncio
async def test_a_saved_decision_does_not_post_on_a_thread_shown_only_for_its_replies(
    integration_client, scene, driven,  # noqa: F811
):
    owner, writer, doc = scene
    _set(owner, model="local/model")
    other = _mk_thread(integration_client, _OWNER, title="Other")
    _set(other, model="local/model")
    target = (await _suggest(writer, doc, replacement=WORDS))["id"]
    assert not (await _comment(other, parent_id=target, body="Seen by all")).startswith("Error")
    page = object()
    await _frame(page, target, True)
    assert (await _update(owner, target, decision="accept")).startswith("Saved, 1st in line")
    await _frame(page, target, False)
    _set(owner, model="cloud/model")

    result = await _update(owner, target, post_as_is=True)

    assert json.loads(result)["posted"] == []
    assert [item["error"] for item in json.loads(result)["failed"]] == ["Comment not found"]
    assert _row(target)["decision"] is None and WORDS not in result + doc.read_text()


@pytest.mark.asyncio
async def test_a_waiting_agents_wake_quotes_only_what_it_is_shown(integration_client, scene, driven):  # noqa: F811
    owner, writer, doc = scene
    root = json.loads(await _comment(owner, doc_path=str(doc), quote=QUOTE, body="A question"))["comment"]["id"]
    page = object()
    await _frame(page, root, True)
    await _comment(owner, parent_id=root, body="Waiting")
    from doceditor import comments as store

    store.create(_row(root)["artifact_id"], body=WORDS, author="Writer", author_kind="agent",
                 author_thread_id=writer, parent_id=root)
    await _frame(page, root, False)

    wake = _wake(_line(root)[0])["content"]

    assert WORDS not in wake
    assert f"- Writer: {NOT_SHOWN}" in wake


@pytest.mark.asyncio
async def test_an_agent_still_edits_and_withdraws_its_own(scene):  # noqa: F811
    _owner, writer, doc = scene
    comment_id = await _noted(writer, doc)
    suggestion = await _suggest(writer, doc, replacement=WORDS, quote="# Design")

    edited = await _update(writer, comment_id, body="Edited")
    withdrawn = await _tool_decide(writer, suggestion["id"], "reject")

    assert json.loads(edited)["comment"]["body"] == "Edited"
    assert json.loads(withdrawn)["comment"]["decision"] == "rejected"


@pytest.mark.asyncio
async def test_a_run_that_names_its_model_is_checked_on_that_model(scene):  # noqa: F811
    owner, writer, doc = scene
    _set(owner, model="local/model")
    suggestion = await _suggest(writer, doc, replacement=WORDS)
    comment_id = await _noted(writer, doc)
    run = {"_reader_model": "cloud/model"}

    assert await _update(owner, suggestion["id"], decision="accept", **run) == NOT_FOUND
    assert await _update(owner, suggestion["id"], decision="reject", all_from_author=True, **run) == NOT_FOUND
    assert await _update(owner, comment_id, acked=True, **run) == NOT_FOUND
    assert (await _comment(owner, parent_id=comment_id, body="An answer", **run)).startswith("Error")
    overlap = await _comment(owner, doc_path=str(doc), quote="tail sentence anchors", replacement="x", **run)
    assert suggestion["id"] not in overlap and "Writer" not in overlap
    assert _row(suggestion["id"])["decision"] is None and WORDS not in doc.read_text()
