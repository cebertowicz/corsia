"""When a comment's words are recorded as gone: only when it has no place left."""

from __future__ import annotations

import asyncio
import threading

import pytest

from doceditor import (
    comment_actions, comment_anchoring, comment_batch_actions, health_records, live_comments, live_publisher,
    snapshot_reanchor)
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
async def test_an_accepted_replacement_never_records_its_words_as_gone(ownership_scope, tmp_path, monkeypatch):
    """Its words were replaced as asked: neither the save that applies it, which runs before the decision is
    stored, nor a later one records a loss. A comment beside it moves on both saves, so both did record."""
    replacement = "better"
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
    finally:
        await manager.close()


def _gone(scope):
    return {row["comment_id"] for row in _outcome_rows(scope["db"], "document.comment.reanchored")
            if row["result"] == "text_gone"}


async def _accept_one(page, scope, suggestion_id):
    return await comment_actions.decide_suggestion(
        suggestion_id, "accept", user_id=user_id(scope), decided_by="user", actor_thread_id=None, write=legacy_writer)


async def _accept_from_author(page, scope, suggestion_id):
    return await comment_batch_actions.decide_all_from_author(
        suggestion_id, "accept", user_id=user_id(scope), decided_by="user", actor_thread_id=None, write=legacy_writer)


async def _accept_all(page, scope, suggestion_id):
    return await comment_batch_actions.accept_all_open(
        page.artifact_id, user_id=user_id(scope), decided_by="user", actor_thread_id=None, write=legacy_writer)


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [_accept_one, _accept_from_author, _accept_all])
async def test_a_deletion_accepted_before_its_save_is_registered_is_not_a_loss(
        ownership_scope, tmp_path, monkeypatch, accept):
    """Once the decision is stored, the save that applied a suggested deletion doesn't record its words as gone.
    A save registered before the decision still does: nothing it carries tells an Accept from a deletion by hand."""
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    suggestion_id = page.anchor("b", 2, 3, replacement="")
    page.snapshot("a b\nsecond\n")
    decided, order = threading.Event(), []
    publish_one = live_publisher.publish_one

    def publish(*args, **kwargs):
        assert decided.wait(20)
        publish_one(*args, **kwargs)
        order.append("save")

    def recording(record):
        def run(*args, **kwargs):
            result = record(*args, **kwargs)
            order.append("decision")
            decided.set()
            return result
        return run

    monkeypatch.setattr(live_publisher, "publish_one", publish)
    monkeypatch.setattr(comment_actions, "record_decision", recording(comment_actions.record_decision))
    monkeypatch.setattr(comment_batch_actions, "_record_batch", recording(comment_batch_actions._record_batch))
    try:
        await accept(page, ownership_scope, suggestion_id)
        async with asyncio.timeout(10):
            while not entry.publisher.drained:
                await asyncio.sleep(0.02)
        assert order == ["decision", "save"]
        assert _gone(ownership_scope) == set()
    finally:
        decided.set()
        await manager.close()


@pytest.mark.asyncio
async def test_a_comment_the_page_stopped_following_still_records_its_loss(ownership_scope, tmp_path, monkeypatch):
    """A moved comment can be saved before the open page follows its new place, so a save that names no range for a
    comment is no evidence that the comment is newer than the save."""
    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    comment_id = page.anchor("b", 2, 3)
    beside = page.anchor("second", 4, 10)
    page.snapshot("a b\nsecond\n")
    entry.live.ranges.pop(comment_id)
    typing(entry, 2, delete=1, insert="")
    try:
        await _publish(entry, ownership_scope, until=lambda: page.offset(beside) == (3, 9))
        assert _gone(ownership_scope) == {comment_id}
    finally:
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
