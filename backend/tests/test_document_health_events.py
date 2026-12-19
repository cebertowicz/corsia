"""Health events for what a person ships: how a saved write ended, where an anchor went, and the
saves and posts the server refused. Ids, counts and fixed words only — never text, a quote or a path."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from auth_fixtures import OWNER_TOKEN
from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_snapshots, health_records, live_comments, snapshot_reanchor, writer_line
from infra.database import get_db, write_transaction

FIELDS = snapshot_reanchor._ANCHOR_FIELDS
#: Keys that would carry document content into a row.
FORBIDDEN = {"text", "body", "quote", "anchor_text", "drafts", "message", "detail", "summary"}


def _no_free_text(rows):
    """No row carries document text, a quote or a path: every value is an id, a count or a fixed word."""
    for attrs in rows:
        assert not FORBIDDEN & attrs.keys()
        for value in attrs.values():
            assert isinstance(value, (int, float)) or (" " not in str(value) and "/" not in str(value)), value


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    yield connection
    connection.close()


@pytest.fixture
def client(isolated_db, monkeypatch):
    from doceditor import live_runtime
    from main import app

    # This client runs no lifespan, so a manager left by an integration test's app has no loop here.
    monkeypatch.setattr(live_runtime, "_manager", None)
    return TestClient(app, raise_server_exceptions=False)


def events(db, name):
    return [json.loads(row[0]) for row in
            db.execute("SELECT attributes FROM outcome_events WHERE event_name=?", (name,)).fetchall()]


def _document(db):
    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    db.commit()
    return artifact_id


def _saved_row(db, artifact_id, agent_id, root_id):
    """One saved writer-line row, as ``admit`` leaves it."""
    line_id = f"line-{uuid.uuid4().hex}"
    with write_transaction(db, scope="test_health_line") as connection:
        connection.execute(
            "INSERT INTO doc_comment_writer_line(id,root_id,artifact_id,agent_thread_id,user_id,ops,saved_at) "
            "VALUES (?,?,?,?,?,?,'2026-12-19T00:00:00+00:00')",
            (line_id, root_id, artifact_id, agent_id, "owner-token", "[]"))
    return db.execute("SELECT * FROM doc_comment_writer_line WHERE id=?", (line_id,)).fetchone()


def _joined(row):
    """A line row as the wake join reads it: no wake message, so no live turn answers it."""
    return {**dict(row), "delivery_state": None, "active_turn_id": None, "turn_status": None}


def _version(db, text):
    with write_transaction(db, scope="test_health_version") as connection:
        return comment_snapshots.intern(connection, text)


def _anchored(db, artifact_id, snapshot_id, start=4, end=9):
    """One anchored comment on ``artifact_id``, its quote at ``start``..``end`` of ``snapshot_id``."""
    comment, _feedback = add_comment(db, artifact_id, author_kind="user", author_id=None)
    db.execute("UPDATE doc_comments SET snapshot_id=?, anchor_text='words', from_off=?, to_off=? WHERE id=?",
               (snapshot_id, start, end, comment["id"]))
    db.commit()
    row = db.execute(f"SELECT snapshot_id, {', '.join(FIELDS)} FROM doc_comments WHERE id=?",
                     (comment["id"],)).fetchone()
    return comment["id"], {"id": comment["id"], "expected_snapshot_id": row[0],
                           "expected_anchor": tuple(row[1:])}


# --- document.writer_line.ended ---------------------------------------------------------------


def test_a_line_that_posts_records_done(db):
    artifact_id = _document(db)
    seed_thread(db, "writer")
    db.commit()
    with write_transaction(db, scope="test_health_done") as connection:
        writer_line.settle(connection, _saved_row(db, artifact_id, "writer", "root-1"), "posted_as_is")
    (attrs,) = events(db, "document.writer_line.ended")
    assert attrs["result"] == "done"
    assert attrs["artifact_id"] == artifact_id
    assert attrs["wakes"] == 0 and attrs["minutes_waited"] >= 0
    _no_free_text([attrs])


def test_a_line_that_cannot_post_records_refused_and_a_failed_step_records_failed(db):
    artifact_id = _document(db)
    seed_thread(db, "writer")
    db.commit()
    with write_transaction(db, scope="test_health_refused") as connection:
        writer_line._drop(connection, _saved_row(db, artifact_id, "writer", "root-2"),
                          "your thread could not take the wake", "refused")
        _saved_row(db, artifact_id, "writer", "root-3")
        writer_line._drop_head(connection, "root-3", "reference-1")
    assert sorted(attrs["result"] for attrs in events(db, "document.writer_line.ended")) == ["failed", "refused"]


def test_a_turn_that_ends_unanswered_records_timed_out(db):
    artifact_id = _document(db)
    seed_thread(db, "writer")
    db.commit()
    row = _saved_row(db, artifact_id, "writer", "root-4")
    with write_transaction(db, scope="test_health_timeout") as connection:
        connection.execute("UPDATE doc_comment_writer_line SET state='woken' WHERE id=?", (row["id"],))
        woken = db.execute("SELECT * FROM doc_comment_writer_line WHERE id=?", (row["id"],)).fetchone()
        writer_line._settle_ended(connection, _joined(woken), None)
    (attrs,) = events(db, "document.writer_line.ended")
    assert attrs["result"] == "timed_out"


# --- document.comment.reanchored ---------------------------------------------------------------


def test_a_closed_page_reanchor_records_kept_and_text_gone_and_never_an_ambiguous_one(db):
    artifact_id = _document(db)
    text = _version(db, "the words are still here")
    _kept, kept = _anchored(db, artifact_id, text)
    _gone, gone = _anchored(db, artifact_id, text)
    gone["cause"] = "quote_mismatch"
    _unclear, unclear = _anchored(db, artifact_id, text)
    unclear["cause"] = "ambiguous"
    with write_transaction(db, scope="test_health_reanchored") as connection:
        snapshot_reanchor.persist_updates(connection, artifact_id, "a different document now",
                                          updates=[{**kept, "from_off": 9, "to_off": 15}],
                                          invalid=[gone, unclear])
    rows = {attrs["comment_id"]: attrs for attrs in events(db, "document.comment.reanchored")}
    assert rows[_kept]["result"] == "kept" and rows[_kept]["path"] == "closed_page"
    assert rows[_gone]["result"] == "text_gone" and rows[_gone]["cause"] == "quote_mismatch"
    assert _unclear not in rows, "a reason that means the server could not tell is never called text gone"
    _no_free_text(rows.values())


def test_a_live_publication_reports_only_the_comments_that_lost_their_words(db):
    artifact_id = _document(db)
    text = _version(db, "the words are still here")
    _kept, kept = _anchored(db, artifact_id, text, start=13, end=18)
    gone_id, gone = _anchored(db, artifact_id, text, start=0, end=5)
    with write_transaction(db, scope="test_health_live_edit") as connection:
        lost = comment_snapshots.pair_published_positions(connection, artifact_id, "here are the words now")
        health_records.reanchored(connection, artifact_id, "live_edit", lost)
    (attrs,) = events(db, "document.comment.reanchored")
    assert (attrs["comment_id"], attrs["result"], attrs["path"]) == (gone_id, "text_gone", "live_edit")
    assert kept["id"] not in {attrs["comment_id"]}, "an unchanged re-pair records nothing"
    _no_free_text([attrs])


def test_a_failed_outside_write_judgement_is_one_event_per_occurrence_and_reads_no_comments(db):
    artifact_id = _document(db)
    before = db.execute("SELECT COUNT(*) FROM doc_comments").fetchone()[0]
    health_records.outside_write_reanchored(artifact_id)
    health_records.outside_write_reanchored(artifact_id)
    rows = events(db, "document.comment.reanchored")
    assert [(attrs["result"], attrs["path"]) for attrs in rows] == [("fallback", "outside_write")] * 2
    assert db.execute("SELECT COUNT(*) FROM doc_comments").fetchone()[0] == before


def test_only_a_failed_judgement_counts_as_a_fallback():
    async def refuse(*_args, **_kwargs):
        raise RuntimeError("could not read the document")

    async def judge():
        original = live_comments.outside_write_judgement
        live_comments.outside_write_judgement = refuse
        try:
            assert await live_comments.judge_outside_write(None, None, "artifact-1") == (None, True)
        finally:
            live_comments.outside_write_judgement = original
        assert await live_comments.judge_outside_write(None, None, None) == (None, False)

    asyncio.run(judge())
    live = SimpleNamespace(ranges={"c": (0, 1)}, text="text", track_range=lambda *_args: None)
    assert live_comments.settle_places(live, None) is False
    original = live_comments.carried_places
    live_comments.carried_places = lambda _live, _judgement: None
    try:
        assert live_comments.settle_places(live, ("projection", {})) is True
    finally:
        live_comments.carried_places = original


# --- document.save.refused ---------------------------------------------------------------------


def test_an_editor_save_refused_for_a_changed_base_records_one_refusal(db):
    from infra import config
    from registry import service

    seed_thread(db, "owner")
    shared = Path(config.WORKSPACE) / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    doc = shared / f"edited-{uuid.uuid4().hex[:8]}.md"
    doc.write_text("# Doc\n")
    try:
        registered = service.register_write_strict("owner", str(doc), db=db)
        db.commit()
        health_records.save_refused(str(doc), "stale_base")
        (attrs,) = events(db, "document.save.refused")
        assert attrs == {"reason": "stale_base", "artifact_id": str(registered["id"])}
        assert str(doc) not in json.dumps(attrs), "no path rides in the row"
    finally:
        doc.unlink(missing_ok=True)


# --- document.comment.posted -------------------------------------------------------------------


def test_a_persons_document_post_records_its_outcome_and_the_401_records_nothing(client, isolated_db):
    db = get_db()
    try:
        seed_thread(db, "ui")
        db.execute("UPDATE threads SET user_id=? WHERE id='ui'", ("owner-token",))
        artifact_id = seed_document(db, "ui")
        db.commit()
    finally:
        db.close()

    posted = client.post(f"/api/artifacts/{artifact_id}/comments?token={OWNER_TOKEN}",
                         json={"body": "Keep this.", "client_id": "health-post-1",
                               "delivery_policy": "document-held"})
    assert posted.status_code == 200, posted.text
    refused = client.post(f"/api/artifacts/{artifact_id}/comments?token={OWNER_TOKEN}",
                          json={"body": "   ", "client_id": "health-post-2",
                                "delivery_policy": "document-held"})
    assert refused.status_code == 400, refused.text
    anonymous = client.post(f"/api/artifacts/{artifact_id}/comments?token=no-such-token",
                            json={"body": "Keep this.", "client_id": "health-post-3",
                                  "delivery_policy": "document-held"})
    assert anonymous.status_code == 401

    db = get_db()
    try:
        rows = events(db, "document.comment.posted")
    finally:
        db.close()
    assert sorted(attrs["result"] for attrs in rows) == ["ok", "refused"]
    assert len([attrs for attrs in rows if attrs["result"] == "refused"]) == 1, \
        "the 401 is not a post the server refused"
    assert next(attrs for attrs in rows if attrs["result"] == "ok")["comment_id"]
    _no_free_text(rows)


def test_a_persons_chat_post_records_its_outcome(isolated_db):
    from api.chat_comment_views import PostRequest, post_chat_comment

    db = get_db()
    try:
        seed_thread(db, "chat-thread")
        db.execute("UPDATE threads SET user_id=?, next_message_seq=2 WHERE id=?", ("owner-token", "chat-thread"))
        db.commit()
    finally:
        db.close()

    user = {"id": "owner-token"}
    with pytest.raises(Exception) as missing:
        asyncio.run(post_chat_comment("chat-thread", PostRequest(input_id="chat-input-1"), user=user))
    assert getattr(missing.value, "status_code", None) == 400, missing.value
    with pytest.raises(Exception) as gone:
        asyncio.run(post_chat_comment("no-such-chat", PostRequest(input_id="chat-input-2"), user=user))
    assert getattr(gone.value, "status_code", None) == 404

    db = get_db()
    try:
        rows = events(db, "document.comment.posted")
    finally:
        db.close()
    assert [attrs["result"] for attrs in rows] == ["refused"], "a chat that does not exist is not recorded"