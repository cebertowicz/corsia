"""Chat answers are indexed at write time and read per person."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from auth_fixtures import OTHER_TOKEN, OWNER_TOKEN, OWNER_USER
from doc_feedback_helpers import seed_thread
from infra.chat_comment_answers import AnswerStepText, parse_answers, strip_answer_tags, visible_answer_content
from chat_answer_tag_cases import TAG_CASES
from infra.database import get_db, initialize_schema
from infra.database_migrations import migrate_to_current
from infra.queries import insert_message
from infra.reply_context import RejectedComments, require_every_comment
from infra.schema import SCHEMA_VERSION
from infra.sidebar_preview import sidebar_update
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


@pytest.fixture
def focus_off(monkeypatch):
    """Focus off: every assistant step reaches the person, so the stream holds an answer section."""
    monkeypatch.setattr("infra.chat_comment_answers.focus_mode_on", lambda db=None: False)


def _seed(db):
    seed_thread(db, "thread")
    db.execute("UPDATE threads SET user_id=?, next_message_seq=2 WHERE id='thread'", (OWNER_USER,))
    metadata = json.dumps({"reply_context": {"comments": [{"cid": "c1.1"}, {"cid": "c1.2"}]}})
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES ('target','thread','assistant','text','2026-01-01',0)")
    db.execute("INSERT INTO messages(id,thread_id,role,content,metadata,created_at,seq,input_order) "
               "VALUES ('question','thread','user','text',?,'2026-01-01',1,1)", (metadata,))
    db.executemany("INSERT INTO chat_comments(thread_id,target_message_id,user_message_id,cid,created_at) VALUES ('thread','target','question',?,'2026-01-01')", [('c1.1',), ('c1.2',)])
    db.commit()


def _answer(db, text="[c1.1][c1.2] shared\n\nmore detail\n\n[c1.9] unknown"):
    return insert_message("thread", "assistant", text, {"turn_unbound_reason": "legacy_import", "for_user": True},
                          msg_id="answer", db=db, created_at="2026-01-02")


def test_parser_places_multitag_sections_and_leaves_uncited_text():
    parsed = parse_answers("intro\n\n[c1.1][c1.2] shared\n\nmore\n\n[c1.3] final", "answer")
    assert parsed["c1.1"] == parsed["c1.2"] == [{"text": "shared\n\nmore", "assistant_message_id": "answer"}]
    assert parsed["c1.3"][0]["text"] == "final"
    assert "intro" not in str(parsed)
    trailing = parse_answers("leading post\n\n[c1.1] answer\n\ntrailing paragraph", "answer")
    assert trailing["c1.1"][0]["text"] == "answer\n\ntrailing paragraph"
    assert "leading post" not in str(trailing)


@pytest.mark.parametrize(('text', 'cids', 'expected'), [
    ('Introduction\n\n[c1.1][c1.2] shared answer', ['c1.1', 'c1.2'], 'Introduction'),
    ('[c1.9] unknown\n\n[c1.1] placed', ['c1.1'], '[c1.9] unknown'),
    ('Leading post\n\n[c1.1] answer\n\nTrailing paragraph', ['c1.1'], 'Leading post'),
    ('[c1.1] answer', ['c1.1'], ''),
])
def test_visible_content_keeps_only_unplaced_sections(text, cids, expected):
    assert visible_answer_content(text, cids) == expected


@pytest.mark.parametrize(('text', 'expected'), [
    ('[c5.1] Moved. Tonight runs at 4 AM.', 'Moved. Tonight runs at 4 AM.'),
    ('Two answers:\n\n[c1.1][c1.2] shared\n\n[c1.3] final', 'Two answers:\n\nshared\n\nfinal'),
    ('See [c1.1] inline, not a section', 'See [c1.1] inline, not a section'),
    (None, None),
])
def test_strip_answer_tags_keeps_the_text(text, expected):
    assert strip_answer_tags(text) == expected


def test_thread_list_preview_hides_answer_tags(isolated_db):
    from main import app
    db = get_db()
    try:
        _seed(db)
        _answer(db, "[c1.1] Moved. Tonight runs at 4 AM.")
        db.commit()
    finally:
        db.close()
    listed = TestClient(app).get(f"/api/threads?token={OWNER_TOKEN}").json()["threads"]
    # The answer is answer-only, so chat's last visible message (and the preview) is the one before it.
    assert [t["last_message"] for t in listed if t["id"] == "thread"] == ["text"]
    assert sidebar_update("thread")["last_message"] == "text"


@pytest.mark.parametrize(('text', 'before', 'visible'), TAG_CASES)
def test_tag_cases_find_the_first_section(text, before, visible):
    assert bool(parse_answers(text, 'answer')) == (before is not None)
    if before is not None:
        assert AnswerStepText().feed(text) == before
    stream = AnswerStepText()
    assert ''.join(stream.feed(char) for char in text) == visible


def test_live_update_carries_its_placed_answers(isolated_db):
    """An update sent mid-turn reaches the page with its placed answers already out of its chat text."""
    from infra.send_broadcast import project_input_message, read_input_broadcast_row
    db = get_db()
    try:
        _seed(db)
        insert_message("thread", "assistant", "Intro\n\n[c1.1] placed\n\n[c1.9] unknown",
                       {"for_user": True, "turn_unbound_reason": "legacy_import"},
                       msg_id="update", db=db, created_at="2026-01-02")
        insert_message("thread", "assistant", "No answers here", {"for_user": True, "turn_unbound_reason": "legacy_import"},
                       msg_id="plain", db=db, created_at="2026-01-03")
        db.commit()
        pushed = project_input_message(read_input_broadcast_row("update", db=db))
        plain = project_input_message(read_input_broadcast_row("plain", db=db))
    finally:
        db.close()
    assert pushed["chat_answer_cids"] == ["c1.1"]
    assert pushed["chat_visible_content"] == "Intro\n\n[c1.9] unknown"
    assert "chat_answer_cids" not in plain and "chat_visible_content" not in plain


def test_malformed_cid_is_rejected():
    with pytest.raises(RejectedComments) as exc:
        require_every_comment({"comments": [{}]}, {"comments": [{"cid": "c1.invalid"}]})
    assert exc.value.positions == [1]


def test_fresh_and_upgraded_schema():
    assert_upgrade_matches_fresh("chat_comments", "chat_comment_answers", "chat_comment_views")
    db = upgraded_v041()
    rows = db.execute("SELECT user_message_id,cid,assistant_message_id FROM chat_comment_answers").fetchall()
    assert [tuple(row) for row in rows] == [("message-4", "c1.1", "message-5")]
    db.close()


def test_write_places_known_answers(isolated_db):
    db = get_db()
    try:
        _seed(db)
        _answer(db)
        # The section opens with both ids; its answer goes to the first comment's thread only.
        assert [r[0] for r in db.execute("SELECT cid FROM chat_comment_answers ORDER BY cid")] == ["c1.1"]
        db.rollback()
    finally:
        db.close()


@pytest.mark.parametrize(("text", "placed", "visible"), [
    ("[c1.1][c1.2] shared", ["c1.1"], ""),
    ("[c1.9][c1.2] shared", ["c1.2"], ""),
    ("Intro\n\n[c1.2] [c1.1] shared", ["c1.2"], "Intro"),
    ("[c1.1] one\n\n[c1.2] two", ["c1.1", "c1.2"], ""),
    ("[c1.1] one\n\n[c1.1][c1.2] more", ["c1.1"], ""),
])
def test_each_answer_is_placed_in_one_comment_thread(isolated_db, text, placed, visible):
    db = get_db()
    try:
        _seed(db)
        _answer(db, text)
        assert [r[0] for r in db.execute("SELECT cid FROM chat_comment_answers ORDER BY cid")] == placed
        assert db.execute("SELECT content FROM chat_visible_content WHERE message_id='answer'").fetchone()[0] == visible
        db.rollback()
    finally:
        db.close()


def _seed_readable(db):
    _seed(db)
    comments = [{"cid": cid, "seq": 0, "quote": "text", "note": "why?", "from_off": 0} for cid in ("c1.1", "c1.2")]
    db.execute("UPDATE messages SET metadata=? WHERE id='question'",
               (json.dumps({"reply_context": {"comments": comments}}),))


def _agent_answers(db):
    """What the agent's answers say in the threads of c1.1 and c1.2."""
    from infra.chat_comment_index import attach_comments

    page = [{"id": "target", "role": "assistant"}]
    attach_comments(db, "thread", OWNER_USER, page)
    return [[a["text"] for a in thread["answers"] if a["author_kind"] == "agent"] for thread in page[0]["chat_comments"]]


@pytest.mark.parametrize(("text", "threads", "visible"), [
    ("[c1.1][c1.2] shared", [["shared"], []], ""),
    ("[c1.1][c1.2] shared\n\n[c1.2] two", [[], ["shared\n\ntwo"]], ""),
    ("[c1.1][c1.2] shared\n\n[c1.2][c1.1] again", [["shared\n\nagain"], []], ""),
    ("[c1.1] one\n\n[c1.2] two\n\n[c1.1][c1.2] shared", [["one\n\nshared"], []], "[c1.2] two"),
])
def test_words_that_name_several_comments_show_in_one_thread(isolated_db, caplog, text, threads, visible):
    """Words that never went through post_update, which refuses them, are placed so that none shows twice."""
    db = get_db()
    try:
        _seed_readable(db)
        _answer(db, text)
        assert _agent_answers(db) == threads
        assert db.execute("SELECT content FROM chat_visible_content WHERE message_id='answer'").fetchone()[0] == visible
        assert "named several comments; ids not placed: 1, thread thread message answer" in caplog.text
        db.rollback()
    finally:
        db.close()


def test_answers_that_name_one_comment_each_log_nothing(isolated_db, caplog):
    db = get_db()
    try:
        _seed_readable(db)
        _answer(db, "[c1.1] one\n\n[c1.2] two")
        assert _agent_answers(db) == [["one"], ["two"]]
        assert "named several comments" not in caplog.text
        db.rollback()
    finally:
        db.close()


def test_an_answer_saved_in_two_threads_before_still_shows_in_both(isolated_db):
    db = get_db()
    try:
        _seed_readable(db)
        _answer(db, "[c1.1][c1.2] shared")
        db.execute("INSERT OR IGNORE INTO chat_comment_answers VALUES ('thread','question','c1.2','answer','2026-01-02')")
        assert _agent_answers(db) == [["shared"], ["shared"]]
        db.rollback()
    finally:
        db.close()


def _closing_text(db, text="[c1.1] Moved."):
    return insert_message("thread", "assistant", text, {"turn_unbound_reason": "legacy_import"},
                          msg_id="closing", db=db, created_at="2026-01-02")


def _sent(db):
    return insert_message("thread", "assistant", "[c1.1] Moved.", {"turn_unbound_reason": "legacy_import", "for_user": True},
                          msg_id="sent", db=db, created_at="2026-01-03")


def test_closing_text_places_no_answer_but_a_sent_message_places_one(isolated_db):
    db = get_db()
    try:
        _seed(db)
        _closing_text(db)
        assert db.execute("SELECT count(*) FROM chat_comment_answers").fetchone()[0] == 0
        assert db.execute("SELECT 1 FROM chat_visible_content").fetchone() is None
        _sent(db)
        assert [tuple(r) for r in db.execute("SELECT cid,assistant_message_id FROM chat_comment_answers")] == [("c1.1", "sent")]
        db.rollback()
    finally:
        db.close()


def test_a_saved_closing_text_row_is_not_placed_again_and_is_left_alone(isolated_db):
    db = get_db()
    try:
        _seed(db)
        _closing_text(db)
        # A row an earlier version placed from closing text, beside the sent answer.
        db.execute("INSERT INTO chat_comment_answers VALUES ('thread','question','c1.1','closing','2026-01-02')")
        _sent(db)
        assert [r[0] for r in db.execute("SELECT assistant_message_id FROM chat_comment_answers ORDER BY 1")] == ["closing", "sent"]
        db.rollback()
    finally:
        db.close()


def test_with_focus_off_closing_text_is_shown_so_it_places_its_answer(isolated_db):
    from infra.settings import set_setting

    db = get_db()
    try:
        _seed(db)
        set_setting("features", {"focus_mode": False}, db=db)
        _closing_text(db)
        assert [r[0] for r in db.execute("SELECT assistant_message_id FROM chat_comment_answers")] == ["closing"]
        db.rollback()
    finally:
        db.close()


def test_write_saves_the_chat_text_once_and_keeps_the_message_as_written(isolated_db):
    text = "Intro\n\n[c1.1][c1.2] shared\n\n[c1.9] unknown"
    db = get_db()
    try:
        _seed(db)
        _answer(db, text)
        insert_message("thread", "assistant", "Plain\n\n[c1.9] unknown", {"turn_unbound_reason": "legacy_import", "for_user": True},
                       msg_id="unplaced", db=db, created_at="2026-01-03")
        db.commit()
        assert db.execute("SELECT content FROM messages WHERE id='answer'").fetchone()[0] == text
        assert [tuple(row) for row in db.execute("SELECT message_id,thread_id,content FROM chat_visible_content")] == [
            ("answer", "thread", "Intro\n\n[c1.9] unknown"),
        ]
    finally:
        db.close()


def test_deleting_a_comment_keeps_its_answer_out_of_chat(isolated_db):
    from infra.chat_comment_index import attach_comments
    db = get_db()
    try:
        _seed(db)
        _answer(db, "Intro\n\n[c1.1] answer")
        db.execute("DELETE FROM chat_comments WHERE cid='c1.1'")
        db.commit()
        page = [{"id": "answer", "role": "assistant", "content": "Intro\n\n[c1.1] answer"}]
        attach_comments(db, "thread", OWNER_USER, page)
    finally:
        db.close()
    assert page[0]["chat_visible_content"] == "Intro"
    assert page[0]["chat_answer_cids"] == []


def test_migration_saves_chat_text_for_messages_answered_before_it(tmp_path):
    """A database at 186 holding answered messages gets their chat text, once."""
    db = sqlite3.connect(tmp_path / "answered.db")
    initialize_schema(db)
    db.row_factory = None
    _seed(db)
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES "
               "('old-answer','thread','assistant','Intro\n\n[c1.1] old\n\n[c1.9] unplaced','2026-01-02',2),"
               "('old-plain','thread','assistant','Plain [c1.1] words','2026-01-03',3)")
    db.executemany("INSERT INTO chat_comment_answers VALUES ('thread','question',?,'old-answer','2026-01-02')",
                   [("c1.1",), ("c1.2",)])
    db.execute("DROP TABLE chat_visible_content")
    db.execute("PRAGMA user_version=186")
    db.commit()
    result = migrate_to_current(db, SCHEMA_VERSION)
    assert (result.from_version, result.to_version) == (186, SCHEMA_VERSION)
    assert db.execute("SELECT message_id,content FROM chat_visible_content").fetchall() == [
        ("old-answer", "Intro\n\n[c1.9] unplaced"),
    ]
    assert db.execute("SELECT content FROM messages WHERE id='old-answer'").fetchone()[0].endswith("[c1.9] unplaced")
    assert migrate_to_current(db, SCHEMA_VERSION).migrated is False
    db.close()


def test_route_stamps_the_newest_seen_answer_and_checks_ownership(isolated_db):
    from main import app
    db = get_db()
    try:
        _seed(db)
    finally:
        db.close()
    client = TestClient(app)
    url = "/api/threads/thread/messages/question/comments/c1.1/viewed"
    headers = {"Authorization": f"Bearer {OWNER_TOKEN}"}

    def unread_and_stamps():
        db = get_db()
        try:
            from doceditor.reply_attention import chat_reply_items
            items = chat_reply_items(db, OWNER_USER, "thread")
            count = items[0]['detail']['unread_count'] if items else 0
            return count, [r[0] for r in db.execute("SELECT seen_at FROM chat_comment_views")]
        finally:
            db.close()

    assert client.post(url, headers={"Authorization": f"Bearer {OTHER_TOKEN}"}, json={"assistant_message_id": "answer"}).status_code == 404
    # An answer not yet committed cannot move the stamp.
    assert client.post(url, headers=headers, json={"assistant_message_id": "answer"}).status_code == 200
    db = get_db()
    try:
        _answer(db, "[c1.1] one\n\n[c1.2] two")
        db.commit()
    finally:
        db.close()
    assert unread_and_stamps() == (2, [])
    assert client.post(url, headers=headers, json={"assistant_message_id": "answer"}).status_code == 200
    assert unread_and_stamps() == (1, ["2026-01-02"])
    db = get_db()
    try:
        insert_message("thread", "assistant", "[c1.1] again", {"turn_unbound_reason": "legacy_import", "for_user": True},
                       msg_id="answer-2", db=db, created_at="2026-01-04")
        db.commit()
    finally:
        db.close()
    assert unread_and_stamps() == (2, ["2026-01-02"])
    # A newer answer arriving after the first reply was opened stays unread.
    assert client.post(url, headers=headers, json={"assistant_message_id": "answer"}).status_code == 200
    assert unread_and_stamps() == (2, ["2026-01-02"])
    assert client.post(url, headers=headers, json={"assistant_message_id": "answer-2"}).status_code == 200
    assert unread_and_stamps() == (1, ["2026-01-04"])
    assert client.post(url, headers=headers, json={"assistant_message_id": "answer"}).status_code == 200
    assert unread_and_stamps() == (1, ["2026-01-04"])


def test_viewing_one_answer_to_several_replies_clears_it_once(isolated_db):
    from doceditor.reply_attention import chat_reply_items
    from infra.chat_comment_index import place_comments
    from main import app

    db = get_db()
    try:
        _seed(db)
        metadata = {'reply_context': {'comments': [
            {'cid': 'c2.1', 'seq': 0, 'root_user_message_id': 'question', 'root_cid': 'c1.1'},
            {'cid': 'c2.2', 'seq': 0, 'root_user_message_id': 'question', 'root_cid': 'c1.1'},
        ]}}
        db.execute("INSERT INTO messages(id,thread_id,role,content,metadata,created_at,seq,input_order) "
                   "VALUES ('followup','thread','user','',?,'2026-01-02',2,2)", (json.dumps(metadata),))
        place_comments(db, 'thread', 'followup', metadata, '2026-01-02')
        db.execute("UPDATE threads SET next_message_seq=3 WHERE id='thread'")
        insert_message('thread', 'assistant', '[c2.1][c2.2] shared', {'turn_unbound_reason': 'legacy_import', 'for_user': True},
                       msg_id='shared-answer', db=db, created_at='2026-01-03')
        db.commit()
    finally:
        db.close()
    db = get_db()
    try:
        assert chat_reply_items(db, OWNER_USER, 'thread')[0]['detail']['unread_count'] == 1
    finally:
        db.close()
    # The thread shows the shared answer once, under c2.1; viewing it there clears it.
    response = TestClient(app).post('/api/threads/thread/messages/followup/comments/c2.1/viewed',
                                    headers={'Authorization': f'Bearer {OWNER_TOKEN}'},
                                    json={'assistant_message_id': 'shared-answer'})
    assert response.status_code == 200
    db = get_db()
    try:
        assert chat_reply_items(db, OWNER_USER, 'thread') == []
    finally:
        db.close()


def test_deleting_a_thread_removes_only_its_chat_comment_rows(isolated_db):
    from core.thread_family import delete_thread_family
    from infra.database import write_transaction

    db = get_db()
    try:
        _seed(db)
        _answer(db)
        db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES ('followup','thread','user','x','t',3)")
        db.execute("INSERT INTO chat_comments(thread_id,target_message_id,user_message_id,cid,created_at,root_user_message_id,root_cid) "
                   "VALUES ('thread','target','followup','c2.1','t','question','c1.1')")
        db.execute("INSERT INTO chat_comment_answers VALUES ('thread','followup','c2.1','answer','t')")
        db.execute("INSERT INTO chat_comment_views VALUES (?,?,?,?)", (OWNER_USER, 'followup', 'c2.1', 't'))
        seed_thread(db, "other")
        db.execute("INSERT INTO chat_visible_content VALUES ('other-answer','other','')")
        db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq) "
                   "VALUES ('other-question','other','user','x','t',1)")
        db.execute("INSERT INTO chat_comment_answers VALUES ('other','other-question','c1.1','other-answer','t')")
        db.execute("INSERT INTO chat_comments (thread_id,target_message_id,user_message_id,cid,created_at) VALUES (?,?,?,?,?)",
                   ('other', 'other-answer', 'other-question', 'c1.1', 't'))
        db.executemany("INSERT INTO chat_comment_views VALUES (?,?,?,?)", [
            (OWNER_USER, "question", "c1.1", "t"),
            (OWNER_USER, "other-question", "c1.1", "t"),
        ])
        db.commit()
        with write_transaction(db, scope="test_delete_comment_thread") as conn:
            delete_thread_family(conn, ["thread"])
        assert [row[0] for row in db.execute("SELECT thread_id FROM chat_comment_answers")] == ["other"]
        assert [row[0] for row in db.execute("SELECT thread_id FROM chat_comments")] == ["other"]
        assert [row[0] for row in db.execute("SELECT user_message_id FROM chat_comment_views")] == ["other-question"]
        assert [row[0] for row in db.execute("SELECT message_id FROM chat_visible_content")] == ["other-answer"]
    finally:
        db.rollback()
        db.close()
