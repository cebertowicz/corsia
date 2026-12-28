"""Insertions in the live document use the same suggestion decision path."""
import asyncio
import sqlite3

import pytest

from doceditor import comments, comment_actions
from tests.test_document_live_file_tools import opened
from tests.test_document_live_suggestions import legacy_writer, user_id
from tests.test_shared_document_ownership import ownership_scope as ownership_scope


@pytest.mark.asyncio
async def test_live_insertions_keep_heading_and_creation_order(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute("SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    rows = []
    for text in (" one", " two"):
        row, _ = comments.create_with_status(artifact, body="", author="author", author_kind="agent",
            author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
            replacement=text, insert_after=True, db=scope["db"])
        entry.live.track_range(row["id"], 2, 3)
        rows.append(row)
    try:
        for row in rows:
            await comment_actions.decide_suggestion(row["id"], "accept", user_id=user_id(scope),
                decided_by="user", actor_thread_id=None, write=legacy_writer)
        assert entry.live.text == "a b one two\nsecond\n"
        assert entry.live.path.read_text() == entry.live.text
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_live_accept_whose_decision_was_not_saved_never_inserts_twice(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute("SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    row, _ = comments.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
        replacement=" one", insert_after=True, db=scope["db"])
    entry.live.track_range(row["id"], 2, 3)

    async def accept():
        return await comment_actions.decide_suggestion(row["id"], "accept", user_id=user_id(scope),
            decided_by="user", actor_thread_id=None, write=legacy_writer)

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    try:
        with monkeypatch.context() as broken:
            broken.setattr(comment_actions, "record_decision", fail)
            with pytest.raises(comment_actions.CommentActionError) as refused:
                await accept()
        # The lane put the text back, so the error is the ordinary retry and nothing inserted twice.
        assert refused.value.kind == "unrecorded"
        assert refused.value.message == "Couldn’t accept this suggestion. Try again."
        assert entry.live.text == "a b\nsecond\n"
        assert entry.live.path.read_text() == "a b\nsecond\n"
        await accept()
        assert entry.live.text == "a b one\nsecond\n"
        assert entry.live.path.read_text() == "a b one\nsecond\n"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_a_live_accept_waiting_behind_a_cancelled_one_does_not_insert_again(ownership_scope, tmp_path, monkeypatch):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    artifact = scope["db"].execute("SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
    row, _ = comments.create_with_status(artifact, body="", author="author", author_kind="agent",
        author_thread_id=scope["owner"], anchor_text="b", from_off=2, to_off=3,
        replacement=" one", insert_after=True, db=scope["db"])
    entry.live.track_range(row["id"], 2, 3)
    writing, let_go, save = asyncio.Event(), asyncio.Event(), entry.lane.write

    async def slow_save(*args):
        writing.set()
        await let_go.wait()
        return await save(*args)

    def accept():
        return asyncio.create_task(comment_actions.decide_suggestion(row["id"], "accept", user_id=user_id(scope),
            decided_by="user", actor_thread_id=None, write=legacy_writer))

    monkeypatch.setattr(entry.lane, "write", slow_save)
    try:
        first = accept()
        await asyncio.wait_for(writing.wait(), 10)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = accept()  # passes every check made before it queues: the first edit is still being written
        while not entry.lane._queue:
            assert not second.done()
            await asyncio.sleep(0.01)
        let_go.set()
        with pytest.raises(comment_actions.CommentActionError) as refused:
            await second
        assert refused.value.kind == "unrecorded_kept"
        assert entry.live.text == "a b one\nsecond\n"
    finally:
        let_go.set()
        await manager.close()
