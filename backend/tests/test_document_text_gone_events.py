"""When a comment's words are recorded as gone: only when it has no place left, and never for an Accept."""

from __future__ import annotations

import asyncio
import threading

import pytest

from doceditor import (
    comment_actions, comment_anchoring, health_records, live_comments, live_publisher, snapshot_reanchor)
from doceditor.live_lane import Operation
from doceditor.live_publication_record import WriteActor
from tests.test_document_health_events import (
    _LivePage, _anchored, _document, _outcome_rows, _publish, _version, db as db, events)
from tests.test_document_live_file_tools import opened
from tests.test_document_live_suggestions import legacy_writer, typing, user_id
from tests.test_shared_document_ownership import ownership_scope as ownership_scope


@pytest.mark.parametrize(("text", "recorded"), [
    ("the words are still here", []),
    ("nothing of it is left", [("text_gone", "quote_mismatch")]),
])
def test_a_reload_with_a_version_that_does_not_fit_records_only_words_it_cannot_find(db, text, recorded):
    """A stored version can fail to fit its quote while the ordinary search still finds the words."""
    artifact_id = _document(db)
    comment_id, _row = _anchored(db, artifact_id, _version(db, "a version it was never measured on"))
    threads, _done = comment_anchoring.anchored_threads(artifact_id, None, db, text=text)
    assert [thread["orphaned"] for thread in threads if thread["id"] == comment_id] == [bool(recorded)]
    assert [(row["result"], row["cause"]) for row in events(db, "document.comment.reanchored")] == recorded


@pytest.mark.parametrize(("text", "recorded"), [
    ("now the words are still here", []),
    ("nothing of it is left", [("text_gone", "quote_mismatch")]),
])
def test_a_place_sent_for_older_text_records_only_words_that_are_gone(db, text, recorded):
    artifact_id = _document(db)
    comment_id, _row = _anchored(db, artifact_id, _version(db, "the words are still here"))
    snapshot_reanchor.persist_client_positions(
        db, artifact_id, text, [{"id": comment_id, "from_off": 4, "to_off": 9, "anchor_text": "words"}],
        verify_text=lambda: None)
    assert [(row["result"], row["cause"]) for row in events(db, "document.comment.reanchored")] == recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["better", ""])
async def test_an_accepted_suggestion_never_records_its_words_as_gone(
        ownership_scope, tmp_path, monkeypatch, replacement):
    """Its words were replaced as asked: neither the save that applies it, which runs before the decision is
    stored, nor a later one records a loss. A comment beside it moves on both saves, so both did record."""
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    suggestion_id = page.anchor("b", 2, 3, replacement=replacement)
    beside = page.anchor("second", 4, 10)
    page.snapshot("a b\nsecond\n")
    try:
        await comment_actions.decide_suggestion(
            suggestion_id, "accept", user_id=user_id(ownership_scope), decided_by="user",
            actor_thread_id=None, write=legacy_writer)
        start = 3 + len(replacement)
        await _publish(entry, ownership_scope, until=lambda: page.offset(beside) == (start, start + 6))
        monkeypatch.setattr(health_records, "_today", lambda: "2099-01-01")
        typing(entry, 0, insert="QQQ")
        await _publish(entry, ownership_scope, until=lambda: page.offset(beside) == (start + 3, start + 9))
        rows = _outcome_rows(ownership_scope["db"], "document.comment.reanchored")
        assert [row["result"] for row in rows if row["comment_id"] == beside] == ["kept", "kept"]
        assert [row for row in rows if row["result"] == "text_gone"] == []
        assert entry.publisher.accepted == {}, "a published write needs no note"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_an_older_save_that_left_the_same_text_never_takes_an_accepts_note(
        ownership_scope, tmp_path, monkeypatch):
    """The words are deleted and typed back, and an Accept then deletes them while the first of those saves is still
    being registered. Both leave the same text; only the Accept's own registration knows what it applied. The first
    save, registered after the suggestion was made, can't say its words are gone either: it never followed it."""
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    accept_noted, published = threading.Event(), []
    publish_one, note = live_publisher.publish_one, entry.lane.applied

    def first_waits_for_the_accept(store, row, **kwargs):
        if not published:
            assert accept_noted.wait(20)
        published.append((row, kwargs["accepted"]))
        return publish_one(store, row, **kwargs)

    def noted(*args):
        note(*args)
        accept_noted.set()

    monkeypatch.setattr(live_publisher, "publish_one", first_waits_for_the_accept)
    monkeypatch.setattr(entry.lane, "applied", noted)
    typist = WriteActor(ownership_scope["owner"], "project-alpha")
    try:
        typing(entry, 2, delete=1, insert="")
        await entry.lane.submit(Operation("flush", actor=typist))
        typing(entry, 2, insert="b")
        await entry.lane.submit(Operation("flush", actor=typist))
        suggestion_id = page.anchor("b", 2, 3, replacement="")
        page.snapshot("a b\nsecond\n")
        await comment_actions.decide_suggestion(
            suggestion_id, "accept", user_id=user_id(ownership_scope), decided_by="user",
            actor_thread_id=None, write=legacy_writer)
        async with asyncio.timeout(10):
            while not entry.publisher.drained:
                await asyncio.sleep(0.02)
        (older, older_applied), _typed_back, (accept, accept_applied) = published
        assert older.result_hash == accept.result_hash
        assert (older_applied, accept_applied) == ((), (suggestion_id,))
        rows = _outcome_rows(ownership_scope["db"], "document.comment.reanchored")
        assert [row for row in rows if row["result"] == "text_gone"] == []
        assert entry.publisher.accepted == {}
    finally:
        accept_noted.set()
        await manager.close()


@pytest.mark.asyncio
async def test_deleting_by_hand_the_words_a_suggestion_would_delete_records_them_as_gone(
        ownership_scope, tmp_path, monkeypatch):
    """The text left is what an Accept would leave, but nobody accepted: the suggestion has no place left."""
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    suggestion_id = page.anchor("b", 2, 3, replacement="")
    beside = page.anchor("second", 4, 10)
    page.snapshot("a b\nsecond\n")
    typing(entry, 2, delete=1, insert="")
    try:
        await _publish(entry, ownership_scope, until=lambda: page.offset(beside) == (3, 9))
        rows = {row["comment_id"]: (row["result"], row.get("cause"))
                for row in _outcome_rows(ownership_scope["db"], "document.comment.reanchored")}
        assert rows == {beside: ("kept", None), suggestion_id: ("text_gone", "unplaced")}
        states = {state["id"]: state for state in
                  (await live_comments.positions(entry, page.artifact_id, reload=True))["states"]}
        assert states[suggestion_id]["orphaned"] is True
    finally:
        await manager.close()
