"""Health events for what a person ships: how a saved write ended, where an anchor went, and the
saves and posts the server refused. Ids, counts and fixed words only — never text, a quote or a path."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from auth_fixtures import OWNER_TOKEN
from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_anchoring, comment_snapshots, health_records, live_comments, live_publisher, snapshot_reanchor, writer_line
from infra.database import get_db, write_transaction
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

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


def collisions(db, name):
    """The intake's duplicate counter for one event: a fact recorded again must not read as a collision."""
    return db.execute("SELECT COALESCE(SUM(n),0) FROM outcome_event_counters "
                      "WHERE counter='duplicate_ignored' AND event_name=?", (name,)).fetchone()[0]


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


def test_a_turn_that_ends_unanswered_records_turn_ended(db):
    """No writer-line time limit exists: the drop is the agent's turn ending without posting."""
    artifact_id = _document(db)
    seed_thread(db, "writer")
    db.commit()
    row = _saved_row(db, artifact_id, "writer", "root-4")
    with write_transaction(db, scope="test_health_timeout") as connection:
        connection.execute("UPDATE doc_comment_writer_line SET state='woken' WHERE id=?", (row["id"],))
        woken = db.execute("SELECT * FROM doc_comment_writer_line WHERE id=?", (row["id"],)).fetchone()
        writer_line._settle_ended(connection, _joined(woken), None)
    (attrs,) = events(db, "document.writer_line.ended")
    assert attrs["result"] == "turn_ended"


def test_a_wake_the_server_cannot_send_is_our_failure_not_a_refusal(db, monkeypatch):
    artifact_id = _document(db)
    seed_thread(db, "writer")
    db.commit()
    _saved_row(db, artifact_id, "writer", "root-5")
    monkeypatch.setattr(writer_line, "_gone", lambda *_args: None)
    monkeypatch.setattr(writer_line, "_unable", lambda *_row: None)

    def refuse(*_args, **_kwargs):
        raise ValueError("the thread could not be woken")

    monkeypatch.setattr("events.delivery.enqueue_event_wake", refuse)
    with write_transaction(db, scope="test_health_wake_failed") as connection:
        writer_line.serve(connection, "root-5")
    (attrs,) = events(db, "document.writer_line.ended")
    assert attrs["result"] == "failed"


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


def test_re_running_the_same_closed_page_reanchor_adds_no_second_row(db):
    """The day, not the re-anchor, is the boundary. A reload re-anchors the rows as they now stand and
    judges the same root the same way again, so it writes no second row and a reload cannot inflate the
    share the measure reads. The rematch is built from the current row, not the first one's expectation:
    a stale expectation is an AnchorConflict, which is the product refusing a lost rematch."""
    artifact_id = _document(db)
    text = _version(db, "the words are still here")
    _kept, kept = _anchored(db, artifact_id, text)
    _gone, gone = _anchored(db, artifact_id, text)
    gone["cause"] = "quote_mismatch"
    with write_transaction(db, scope="test_health_reanchor_once") as connection:
        snapshot_reanchor.persist_updates(connection, artifact_id, "a different document now",
                                         updates=[{**kept, "from_off": 9, "to_off": 15}],
                                         invalid=[gone])
    first = events(db, "document.comment.reanchored")
    assert len(first) == 2, "one row per moved root and one per root whose words are gone"

    # The reload: the same root, judged the same way, against the row as it now stands.
    row = db.execute(f"SELECT snapshot_id, {', '.join(FIELDS)} FROM doc_comments WHERE id=?",
                     (_gone,)).fetchone()
    again = {"id": _gone, "expected_snapshot_id": row[0], "expected_anchor": tuple(row[1:]),
             "cause": "quote_mismatch"}
    with write_transaction(db, scope="test_health_reanchor_again") as connection:
        snapshot_reanchor.persist_updates(connection, artifact_id, "a different document now",
                                         updates=[], invalid=[again])
    second = events(db, "document.comment.reanchored")
    assert len(second) == 2, f"the same re-anchor again writes nothing new, got {len(second)}"
    assert [row_["result"] for row_ in second if row_["comment_id"] == _gone] == ["text_gone"]


def test_a_comment_left_where_it_was_records_nothing(db):
    """``resolve`` also returns an unchanged row so its source version can advance; that is not a move."""
    artifact_id = _document(db)
    text = _version(db, "the words are still here")
    moved_id, moved = _anchored(db, artifact_id, text, start=4, end=9)
    stayed_id, stayed = _anchored(db, artifact_id, text, start=13, end=18)
    with write_transaction(db, scope="test_health_stayed") as connection:
        snapshot_reanchor.persist_updates(connection, artifact_id, "a different document now",
                                          updates=[{**moved, "from_off": 9, "to_off": 15},
                                                   {**stayed, "from_off": 13, "to_off": 18}])
    rows = {attrs["comment_id"]: attrs["result"] for attrs in events(db, "document.comment.reanchored")}
    assert rows == {moved_id: "kept"}
    assert stayed_id not in rows, "a comment left where it was is no evidence it moved"


def test_roots_that_moved_are_only_the_ones_whose_offsets_changed(db):
    """The publisher's own test of that set; what a publication records is proved on the live lane below."""
    artifact_id = _document(db)
    snapshot = _version(db, "words here and words there")
    moved_id, _moved = _anchored(db, artifact_id, snapshot, start=0, end=5)
    stayed_id, _stayed = _anchored(db, artifact_id, snapshot, start=15, end=20)
    requoted_id, _requoted = _anchored(db, artifact_id, snapshot, start=0, end=5)
    rows = {row[0]: tuple(row[1:]) for row in db.execute(
        f"SELECT id, snapshot_id, {', '.join(FIELDS)} FROM doc_comments WHERE artifact_id=?", (artifact_id,))}
    applied = [{"id": moved_id, "from_off": 1, "to_off": 6},
               {"id": stayed_id, "from_off": 15, "to_off": 20},
               # An update can ride along because only its quote changed.
               {"id": requoted_id, "from_off": 0, "to_off": 5, "anchor_text": "other words"}]
    assert live_publisher.roots_that_moved(rows, applied) == {moved_id}


def test_a_comment_judged_again_the_same_day_is_skipped_not_counted_as_a_collision(db):
    """An open page re-judges every comment below an edit on each save. The day key keeps that out of the
    rows; it must stay out of the intake's duplicate counter too, where it would read as a recording fault."""
    artifact_id = _document(db)
    snapshot = _version(db, "words here and words there")
    moved_id, _moved = _anchored(db, artifact_id, snapshot, start=0, end=5)
    for _publication in range(3):
        with write_transaction(db, scope="test_health_again") as connection:
            health_records.reanchored(connection, artifact_id, "live_edit", [(moved_id, snapshot, "kept", None)])
    assert len(events(db, "document.comment.reanchored")) == 1
    assert collisions(db, "document.comment.reanchored") == 0


def test_a_page_of_fifty_comments_writes_one_row_per_comment_that_moved(db):
    artifact_id = _document(db)
    snapshot = _version(db, " ".join(f"word{i}" for i in range(60)))
    anchors = [(index * 7, index * 7 + 5) for index in range(50)]
    comments = [_anchored(db, artifact_id, snapshot, start=start, end=end) for start, end in anchors]
    with write_transaction(db, scope="test_health_fifty") as connection:
        snapshot_reanchor.persist_updates(
            connection, artifact_id, "a different document now",
            updates=[{**entry[1], "from_off": start + 3, "to_off": end + 3} for entry, (start, end)
                     in zip(comments, anchors)])
    rows = events(db, "document.comment.reanchored")
    assert len(rows) == 50, "every comment moved, so every comment is one row"
    _no_free_text(rows)


def test_pairing_reports_only_the_roots_whose_words_no_longer_hold(db):
    """That function's own answer; what a publication records is proved on the live lane below."""
    artifact_id = _document(db)
    snapshot = _version(db, "the words are still here")
    _kept, kept = _anchored(db, artifact_id, snapshot, start=13, end=18)
    gone_id, gone = _anchored(db, artifact_id, snapshot, start=0, end=5)
    with write_transaction(db, scope="test_health_live_edit") as connection:
        lost = comment_snapshots.pair_published_positions(connection, artifact_id, "here are the words now")
    assert [(row[0], row[2], row[3]) for row in lost] == [(gone_id, "text_gone", "quote_mismatch")]
    assert kept["id"] not in {row[0] for row in lost}, "an unchanged re-pair is not lost"


def _outcome_rows(db, name):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name=?", (name,)).fetchall()]


async def _publish(entry, scope, until=None):
    """Flush the lane, then wait for ``until`` to hold. The flush's own return says the file was
    written; the publication that registers the comments runs after it, on the lane's drain task,
    so a test waits on what that task writes rather than on the queue, which it also reads."""
    from doceditor.live_lane import Operation
    from doceditor.live_publication_record import WriteActor

    call = await entry.lane.submit(Operation("flush", actor=WriteActor(scope["owner"], "project-alpha")))
    assert call.server_saved, call
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if until is None or until():
            return call
        await asyncio.sleep(0.02)
    raise AssertionError("the publication never reached the database")


class _LivePage:
    """A live document with anchored roots, and the edit that moves, keeps and loses them."""

    def __init__(self, scope, entry):
        from doceditor import comments

        self.scope, self.entry = scope, entry
        self.actor = scope["owner"]
        self.project = "project-alpha"
        self.artifact_id = scope["db"].execute(
            "SELECT id FROM artifact_identities WHERE path=?", (str(entry.live.path),)).fetchone()[0]
        self._comments = comments

    def anchor(self, text, start, end, replacement=None):
        row, _ = self._comments.create_with_status(
            self.artifact_id, body="", author="author", author_kind="agent",
            author_thread_id=self.actor, anchor_text=text, from_off=start, to_off=end,
            replacement=replacement, db=self.scope["db"])
        self.entry.live.track_range(row["id"], start, end)
        return row["id"]

    def offset(self, comment_id):
        """The offsets a root's row holds now, which is what a publication writes."""
        row = self.scope["db"].execute("SELECT from_off, to_off FROM doc_comments WHERE id=?",
                                       (comment_id,)).fetchone()
        return (row[0], row[1]) if row else None

    def snapshot(self, text):
        """Give every root the version it quotes, the way a comment written against a document
        does. A root with no snapshot is never looked at by the pairing check."""
        with write_transaction(self.scope["db"], scope="test_health_events_snapshot") as connection:
            snapshot_id = comment_snapshots.intern(connection, text)
            connection.execute("UPDATE doc_comments SET snapshot_id=? WHERE artifact_id=?",
                               (snapshot_id, self.artifact_id))


@pytest.mark.asyncio
async def test_a_live_publication_records_only_the_roots_whose_offsets_moved(
        ownership_scope, tmp_path, monkeypatch):
    """The live path is where a moving root becomes one row, a root left where it was becomes none,
    and a root the re-anchor pass could not place becomes text gone with the cause the browser is
    already told: the record is checked against the orphaned state the person sees."""
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import typing

    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    page.snapshot("a b\nsecond\n")
    # "a b\nsecond\n": deleting "b" at offset 2 loses it, shifts "second" back, leaves "a" alone. Nothing is
    # typed in its place: a comment whose words are typed over keeps its place on the new ones.
    stayed = page.anchor("a", 0, 1)
    gone = page.anchor("b", 2, 3)
    moved = page.anchor("second", 4, 10)
    page.snapshot("a b\nsecond\n")
    typing(entry, 2, delete=1, insert="")
    try:
        await _publish(entry, ownership_scope,
                       until=lambda: bool(_outcome_rows(ownership_scope["db"], "document.comment.reanchored")))
        attrs = _outcome_rows(ownership_scope["db"], "document.comment.reanchored")
        rows = {row["comment_id"]: (row["result"], row["path"], row.get("cause")) for row in attrs}
        assert rows == {moved: ("kept", "live_edit", None), gone: ("text_gone", "live_edit", "unplaced")}
        assert stayed not in rows, "a root left where it was is no evidence either way"
        _no_free_text(attrs)
        # The record is tied to what the person sees: the browser is told this root is orphaned.
        states = {state["id"]: state for state in
                  (await live_comments.positions(entry, page.artifact_id, reload=True))["states"]}
        assert states[gone]["orphaned"] is True
        assert states[moved]["orphaned"] is False

        # The next day, a second edit. The moved root moves again and gets that day's row. The root
        # that stays unplaced keeps the snapshot it last held, so it is judged again and adds no row:
        # one row per loss, not one per day the page is edited while the comment stays gone.
        # The wait is on the moved root's stored offsets: the offsets and the record are committed
        # together, so once the second publication has moved them its record is already in.
        monkeypatch.setattr(health_records, "_today", lambda: "2099-01-01")
        typing(entry, 0, insert="QQQ")
        await _publish(entry, ownership_scope, until=lambda: page.offset(moved) == (6, 12))
        after = _outcome_rows(ownership_scope["db"], "document.comment.reanchored")
        assert [row["result"] for row in after if row["comment_id"] == moved] == ["kept", "kept"], \
            "the next day's move is its own row"
        second = [row for row in after if row["comment_id"] == gone]
        assert len(second) == 1, f"one row per loss, got {len(second)}"
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["better", ""])
async def test_an_accepted_suggestion_never_records_its_words_as_gone(
        ownership_scope, tmp_path, monkeypatch, replacement):
    """Its words were replaced as asked: neither the save that applies it, which runs before the decision is
    stored, nor a later one records a loss. A comment beside it moves on both saves, so both did record."""
    from doceditor import comment_actions
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import legacy_writer, typing, user_id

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


@pytest.mark.asyncio
async def test_deleting_by_hand_the_words_a_suggestion_would_delete_records_them_as_gone(
        ownership_scope, tmp_path, monkeypatch):
    """The text left is what an Accept would leave, but nobody accepted: the suggestion has no place left."""
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import typing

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


@pytest.mark.asyncio
async def test_a_live_publication_of_fifty_moved_comments_writes_fifty_rows(
        ownership_scope, tmp_path, monkeypatch):
    """The volume the measure is read at, counted through a publication rather than through the
    re-anchor helper."""
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import typing

    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    page = _LivePage(ownership_scope, entry)
    typing(entry, 0, insert="words " * 60)  # a page long enough to hold fifty roots apart
    await _publish(entry, ownership_scope)
    roots = [page.anchor("words", index * 6, index * 6 + 5) for index in range(50)]
    page.snapshot(entry.live.path.read_text())
    try:
        # Two insertions at the head shift every root twice. The second publication records no
        # second row: the day, not the save, is the boundary.
        typing(entry, 0, insert="Z")
        await _publish(entry, ownership_scope, until=lambda: len(
            _outcome_rows(ownership_scope["db"], "document.comment.reanchored")) == 50)
        typing(entry, 0, insert="Y")
        # Wait for the second publication itself: the first root's stored offsets reach their second
        # place in the same transaction as its record would.
        await _publish(entry, ownership_scope, until=lambda: page.offset(roots[0]) == (2, 7))
        rows = _outcome_rows(ownership_scope["db"], "document.comment.reanchored")
        kept = [attrs for attrs in rows if attrs["result"] == "kept"]
        assert len(kept) == 50, f"one row per root and day, not per save, got {len(kept)}"
        assert {attrs["comment_id"] for attrs in kept} == set(roots)
        assert {attrs["path"] for attrs in kept} == {"live_edit"}
        _no_free_text(rows)
    finally:
        await manager.close()


def test_a_failed_outside_write_judgement_is_one_event_per_occurrence_and_reads_no_comments(db):
    artifact_id = _document(db)
    before = db.execute("SELECT COUNT(*) FROM doc_comments").fetchone()[0]
    health_records.outside_write_reanchored(artifact_id)
    health_records.outside_write_reanchored(artifact_id)
    rows = events(db, "document.comment.reanchored")
    assert [(attrs["result"], attrs["path"]) for attrs in rows] == [("fallback", "outside_write")] * 2
    assert db.execute("SELECT COUNT(*) FROM doc_comments").fetchone()[0] == before


def test_each_apart_writer_returns_none_and_raises_nothing_when_the_connection_cannot_be_opened(monkeypatch):
    """A failure of ``get_db`` itself is dropped like any recording failure, and no work runs."""
    def refuse():
        raise RuntimeError("the connection cannot be opened")

    monkeypatch.setattr("infra.database.get_db", refuse)
    writers = (
        lambda: health_records.outside_write_reanchored("artifact-1"),
        lambda: health_records.file_gone_while_open("artifact-1"),
        lambda: health_records.save_refused("/no/such/document.md", "project-1", "base_changed"),
        lambda: health_records.posted_document("artifact-1", "post-1", "ok"),
        lambda: health_records.posted_chat("thread-1", "post-1", "ok"),
    )
    for write in writers:
        assert write() is None


async def _no_actor(_text, _actor):
    return None


async def _no_write(*_args, **_kwargs):
    return None


def test_an_outside_write_stamps_the_file_before_the_fallback_records(tmp_path, monkeypatch):
    """The record awaits a database write that can wait seconds; no coroutine may read a stale on_disk."""
    from doceditor import live_lane
    from doceditor.live_document import LiveDocument
    from doceditor.live_lane import DocumentLane

    path = tmp_path / "document.md"
    path.write_text("hello quote")
    live = asyncio.run(LiveDocument.open(path, tmp_path / "state.sqlite"))
    lane = DocumentLane(live, validate_actor=_no_actor, write=_no_write, artifact_id="artifact-1")
    seen = []

    async def judgement_failed(*_args, **_kwargs):
        return None, True

    monkeypatch.setattr(live_lane, "judge_outside_write", judgement_failed)
    monkeypatch.setattr(live_lane.health_records, "outside_write_reanchored",
                        lambda _artifact_id: seen.append(live.on_disk))
    path.write_text("hello quote, changed outside")
    asyncio.run(lane._import())

    assert seen, "the fallback was not recorded"
    assert seen[0][1] == "hello quote, changed outside", "on_disk was still stale when the record ran"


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
        assert live_comments.settle_places(live, ("projection", {}, {})) is True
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
        health_records.save_refused(str(doc), None, "stale_base")
        (attrs,) = events(db, "document.save.refused")
        assert attrs == {"reason": "stale_base", "artifact_id": str(registered["id"])}
        assert str(doc) not in json.dumps(attrs), "no path rides in the row"
    finally:
        doc.unlink(missing_ok=True)


def test_a_save_to_a_missing_path_outside_the_scope_records_nothing(db):
    """The save answers 'no such file' before it checks the path against the scope's roots; that is a
    path outside the scope, not an editor's document gone, and no other scope's owner is stamped with it."""
    from infra import config
    from doceditor.document_scope import path_write_allowed, scope_bases

    outside = Path(config.WORKSPACE).resolve().parent / f"outside-{uuid.uuid4().hex[:8]}.md"
    assert not path_write_allowed(outside, scope_bases(None, db)), "the test path must be outside the scope"
    health_records.save_refused(str(outside), None, "file_gone")
    assert events(db, "document.save.refused") == []


# --- document.comment.posted -------------------------------------------------------------------


def test_a_post_sent_again_after_a_server_failure_is_one_post_counted_by_its_first_answer(db):
    """The browser sends a failed post again under its own id. That is one post, and the failure the
    person met is what it counts as; the later success is not a second post."""
    artifact_id = _document(db)
    health_records.posted_document(artifact_id, "post-again", "server_error")
    health_records.posted_document(artifact_id, "post-again", "ok", "comment-1")
    assert [attrs["result"] for attrs in events(db, "document.comment.posted")] == ["server_error"]
    assert collisions(db, "document.comment.posted") == 0


def test_a_persons_document_post_records_its_outcome_and_the_401_and_404_record_nothing(client, isolated_db):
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
    nowhere = client.post(f"/api/artifacts/no-such-artifact/comments?token={OWNER_TOKEN}",
                          json={"body": "Keep this.", "client_id": "health-post-4",
                                "delivery_policy": "document-held"})
    assert nowhere.status_code == 404

    db = get_db()
    try:
        rows = events(db, "document.comment.posted")
    finally:
        db.close()
    assert sorted(attrs["result"] for attrs in rows) == ["ok", "refused"]
    assert len([attrs for attrs in rows if attrs["result"] == "refused"]) == 1, \
        "neither the 401 nor a document that doesn't exist is a post the server refused"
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