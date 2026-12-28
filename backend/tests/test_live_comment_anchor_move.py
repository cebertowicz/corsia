"""An accepted anchor move on an open document is what later reads and saves keep."""
import asyncio
import json

import pytest

from doceditor import comment_actions, comments, live_comments
from doceditor.live_lane import Operation
from doceditor.live_publication_record import WriteActor
from doceditor.quote_anchor import anchor_context
from infra import app_loop
from tests.test_document_live_file_tools import opened
from tests.test_document_live_suggestions import legacy_writer, typing, user_id
from tests.test_shared_document_ownership import ownership_scope as ownership_scope
from tools.documents import DocCommentCreateTool, DocCommentsListTool, DocCommentUpdateTool

PLACE = ("anchor_text", "from_off", "to_off")


async def commented(scope, entry, quote="second"):
    value = await DocCommentCreateTool(workspace=scope["workspace"]).execute(
        body="anchor evidence", _thread_id=scope["owner"], artifact_id=entry.artifact_id, quote=quote, client_id="moved")
    assert not value.startswith("Error"), value
    return json.loads(value)["comment"]


async def move(scope, quote, start, end):
    value = await DocCommentUpdateTool().execute(
        "moved", _thread_id=scope["owner"], anchor_text=quote, from_off=start, to_off=end)
    assert not value.startswith("Error"), value
    return json.loads(value)["comment"]


async def listed(scope, entry):
    value = await DocCommentsListTool().execute(
        artifact_id=entry.artifact_id, _thread_id=scope["owner"])
    assert not value.startswith("Error"), value
    return next(row for row in json.loads(value)["comments"] if row["id"] == "moved")


async def saved(scope, entry):
    """Save the open document and wait for the save to reach the comments."""
    await entry.lane.submit(Operation("flush", actor=WriteActor(scope["owner"], "project-alpha")))
    async def published():
        while await asyncio.to_thread(entry.live.store.next_publication):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(published(), 5)


def place(row):
    return tuple(row[key] for key in PLACE)


@pytest.mark.asyncio
async def test_a_listing_after_the_move_returns_the_new_place(ownership_scope, tmp_path, monkeypatch):
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    app_loop.capture(asyncio.get_running_loop())
    try:
        assert place(await commented(ownership_scope, entry)) == ("second", 4, 10)
        assert place(await move(ownership_scope, "eco", 5, 8)) == ("eco", 5, 8)
        assert place(await listed(ownership_scope, entry)) == ("eco", 5, 8)
    finally:
        await manager.close()
        app_loop.clear()


@pytest.mark.asyncio
async def test_a_save_after_the_move_keeps_the_new_place(ownership_scope, tmp_path, monkeypatch):
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    app_loop.capture(asyncio.get_running_loop())
    try:
        await commented(ownership_scope, entry)
        await move(ownership_scope, "eco", 5, 8)
        typing(entry, 0, insert="NEW ")
        await saved(ownership_scope, entry)
        row = ownership_scope["db"].execute(
            "SELECT anchor_text, from_off, to_off FROM doc_comments WHERE id='moved'").fetchone()
        assert tuple(row) == ("eco", 9, 12)
    finally:
        await manager.close()
        app_loop.clear()


@pytest.mark.asyncio
async def test_an_open_page_is_given_the_new_place_and_it_follows_typing(ownership_scope, tmp_path, monkeypatch):
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    app_loop.capture(asyncio.get_running_loop())
    try:
        await commented(ownership_scope, entry)
        await move(ownership_scope, "eco", 5, 8)
        typing(entry, 5, insert="NEW ")  # both the words around the comment and the words inside it change
        typing(entry, 10, insert="xyz")
        answer = await live_comments.positions(entry, entry.artifact_id)
        assert answer["ranges"] == [{"id": "moved", "from_off": 9, "to_off": 15}]
        assert place(await listed(ownership_scope, entry)) == ("exyzco", 9, 15)
    finally:
        await manager.close()
        app_loop.clear()


@pytest.mark.asyncio
async def test_a_moved_suggestion_is_accepted_at_its_new_place(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    app_loop.capture(asyncio.get_running_loop())
    before = entry.live.text
    try:
        comments.create_with_status(
            entry.artifact_id, body="", author="author", author_kind="agent", author_thread_id=scope["owner"],
            anchor_text="second", from_off=4, to_off=10, replacement="ECO", client_id="moved", db=scope["db"])
        entry.live.track_range("moved", 4, 10)
        await move(scope, "eco", 5, 8)
        await comment_actions.decide_suggestion(
            "moved", "accept", user_id=user_id(scope), decided_by="user", actor_thread_id=None, write=legacy_writer)
        assert entry.live.text == before[:5] + "ECO" + before[8:]
    finally:
        await manager.close()
        app_loop.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("typed, tracked", [
    ({"start": 0, "insert": "NEW "}, (9, 12)),
    ({"start": 4, "delete": 6, "insert": "other"}, None),
], ids=["words moved", "words gone"])
async def test_a_move_lands_on_the_text_held_when_it_is_followed(
        ownership_scope, tmp_path, monkeypatch, typed, tracked):
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    prefix, suffix = anchor_context(entry.live.text, 5, 8, "eco")
    try:
        row, _ = comments.create_with_status(
            entry.artifact_id, body="move", author="author", author_kind="agent",
            author_thread_id=ownership_scope["owner"], anchor_text="eco", from_off=5, to_off=8,
            anchor_prefix=prefix, anchor_suffix=suffix, db=ownership_scope["db"])
        entry.live.track_range(row["id"], 2, 3)
        typing(entry, **typed)
        await live_comments.follow_move(entry.live, row, 1)
        assert entry.live.ranges.get(row["id"]) == tracked
        assert entry.live.snapshot == (entry.live.text, entry.live.ranges)
    finally:
        await manager.close()
