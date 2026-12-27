"""An answer to a comment on a task or a decision: where it shows, what it counts for, and the closed item it opens."""

import asyncio
import re

import pytest
from fastapi import HTTPException

from auth_fixtures import OTHER_USER, OWNER_USER
from infra.database import get_db, write_transaction
from item_comment_helpers import (
    AGENT, CONTENT, PERSON, THREAD, USER, activity, add_decision, add_task, answer, close_task, deliver,
    draft_decision, item_comment, own_thread, post,
)
from plans import decisions
from tests.plan_writer_authorizer import raw_plan_seed
from test_chat_comment_not_in_chat import frames, publish_only  # noqa: F401

WORDS = "It keeps working."


@pytest.fixture
def db(isolated_db, frames, publish_only):  # noqa: F811
    connection = get_db()
    own_thread(connection)
    yield connection
    connection.close()


def row_of(queue, key):
    return next((row for row in queue["items"] if row["key"] == key), None)


def notified(queue, key):
    return [row for row in queue["notifications"]["items"] if row["detail"].get("item") == key]


# -- in the item's thread, never in the agent's chat

@pytest.mark.parametrize("closed", [False, True])
def test_an_answer_shows_in_the_items_thread_and_nowhere_in_chat(db, closed):
    from api.chat_comment_views import _threads
    from api.thread_paging import read_authorized_page_with_summaries

    node = add_task(db)
    if closed:
        close_task(db, node)
    post(f"task:{node}")
    answer(db, f"[{deliver(db)}] {WORDS}")
    [thread] = _threads(OWNER_USER, THREAD, [f"task:{node}"])["messages"][0]["chat_comments"]
    assert [(a["text"], a["unread"]) for a in thread["answers"]] == [(WORDS, True)]
    messages, *_rest = read_authorized_page_with_summaries(db, THREAD, None, None, user_id=OWNER_USER)
    for message in messages:
        if message["id"] == "answer":
            assert (message["chat_visible_content"], message["chat_drawn"]) == ("", False)


def test_streamed_text_of_an_items_answer_is_held_back(db, monkeypatch):
    from infra.chat_comment_answers import VisibleAnswerStream

    monkeypatch.setattr("infra.chat_comment_answers.focus_mode_on", lambda db=None: False)
    post(f"task:{add_task(db)}")
    cid = deliver(db)

    async def shown():
        stream = VisibleAnswerStream()
        return "".join([await stream.feed(chunk) for chunk in (f"[{cid}", "] It keeps", " working.")])

    assert asyncio.run(shown()) == ""


def _dot(db) -> bool:
    from infra.thread_updates import latest_by_thread_with_attention

    return THREAD in latest_by_thread_with_attention(db, [THREAD])[1]


def _chat_comment(db, input_id="chat-1") -> str:
    from api.chat_comment_views import PostRequest, post_chat_comment

    seq = db.execute("SELECT next_message_seq FROM threads WHERE id=?", (THREAD,)).fetchone()[0]
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state) "
               "VALUES ('target',?,'assistant','target text','2026-01-01',?,'delivered')", (THREAD, seq))
    db.execute("UPDATE threads SET next_message_seq=? WHERE id=?", (seq + 1, THREAD))
    db.commit()
    comment = {key: value for key, value in item_comment("").items() if key != "item"} | {"seq": seq}
    asyncio.run(post_chat_comment(THREAD, PostRequest(input_id=input_id, comment=comment), user=USER))
    return deliver(db, input_id)


def test_an_answer_only_on_items_puts_no_dot_on_the_chat(db):
    post(f"task:{add_task(db)}")
    answer(db, f"[{deliver(db)}] {WORDS}")
    assert not _dot(db)


def test_an_answer_that_says_anything_else_does(db):
    post(f"task:{add_task(db)}")
    answer(db, f"One more thing.\n\n[{deliver(db)}] {WORDS}")
    assert _dot(db)


def test_an_answer_on_a_chat_comment_too_does(db):
    post(f"task:{add_task(db)}")
    on_item, on_chat = deliver(db), _chat_comment(db)
    answer(db, f"[{on_item}][{on_chat}] {WORDS}")
    assert _dot(db)


def test_chats_own_unread_count_leaves_an_items_answer_out(db):
    from doceditor.reply_attention import chat_reply_items

    post(f"task:{add_task(db)}")
    answer(db, f"[{deliver(db)}] {WORDS}")
    assert chat_reply_items(db, OWNER_USER, THREAD) == []
    answer(db, f"[{_chat_comment(db)}] In chat.", "answer-2", "2099-01-03T00:00:00")
    [item] = chat_reply_items(db, OWNER_USER, THREAD)
    assert item["detail"]["unread_count"] == 1 and item["detail"]["destination"]["id"] == "target"


def test_an_answer_shown_on_an_item_needs_no_wake(db):
    from infra.reply_not_visible_wake import _unanswered_cids

    post(f"task:{add_task(db)}")
    cid = deliver(db)
    db.execute("INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state) "
               "VALUES ('hidden',?,'assistant',?,'2099-01-01',90,'delivered')", (THREAD, f"[{cid}] {WORDS}"))
    db.execute("UPDATE threads SET next_message_seq=91 WHERE id=?", (THREAD,))
    db.commit()
    person = {"id": "box-1", "seq": 1}
    assert _unanswered_cids(db, THREAD, person) == [cid]
    answer(db, f"[{cid}] {WORDS}")
    assert _unanswered_cids(db, THREAD, person) == []


# -- the row in the list, and Notifications once the item has closed

def _view(cid, answer_id="answer"):
    from api.chat_comment_views import _stamp

    assert _stamp(OWNER_USER, THREAD, "box-1", cid, answer_id)


@pytest.mark.parametrize("kind", ["task", "decision"])
def test_the_items_row_counts_its_unread_answers_until_they_are_opened(db, kind):
    key = f"task:{add_task(db)}" if kind == "task" else f"decision:{add_decision(db)['id']}"
    post(key)
    cid = deliver(db)
    assert "unread_replies" not in row_of(activity(db), key)["detail"]
    answer(db, f"[{cid}] {WORDS}")
    queue = activity(db)
    assert row_of(queue, key)["detail"]["unread_replies"] == 1
    assert queue["notifications"] == {"count": 0, "items": []}
    _view(cid)
    assert "unread_replies" not in row_of(activity(db), key)["detail"]


def _mark_read(row, user_id=OWNER_USER):
    from api.attention_notifications import NotificationItem, NotificationsReadBody, _mark_read as mark

    mark(user_id, NotificationsReadBody(items=[NotificationItem(
        item=row["detail"]["item"], thread_id=row["source"]["thread_id"],
        through_answer_id=row["detail"]["latest_answer_id"])]))


@pytest.mark.parametrize("order", ["answered_then_closed", "closed_then_answered"])
@pytest.mark.parametrize("read_by", ["opening", "mark_all_read"])
def test_a_closed_item_with_an_unread_answer_is_in_notifications_until_read(db, order, read_by):
    node = add_task(db)
    key = f"task:{node}"
    post(key)
    cid = deliver(db)
    if order == "closed_then_answered":
        close_task(db, node)
    answer(db, f"[{cid}] {WORDS}")
    if order == "answered_then_closed":
        close_task(db, node)
    queue = activity(db)
    assert row_of(queue, key) is None
    [row] = notified(queue, key)
    assert queue["notifications"]["count"] == 1
    assert (row["title"], row["detail"]["unread"], row["source"]["thread_id"]) == ("Sign the lease", 1, THREAD)
    if read_by == "opening":
        _view(cid)
    else:
        _mark_read(row)
    assert activity(db)["notifications"]["count"] == 0


def test_an_answered_decision_with_an_unread_answer_is_in_notifications(db):
    decision = add_decision(db)
    key = f"decision:{decision['id']}"
    post(key)
    answer(db, f"[{deliver(db)}] {WORDS}")
    _answer_decision(db, decision)
    queue = activity(db)
    assert row_of(queue, key) is None
    [row] = notified(queue, key)
    assert row["title"] == CONTENT["title"]


def test_marking_read_leaves_a_later_answer_unread_and_refuses_a_stranger(db):
    node = add_task(db)
    post(f"task:{node}")
    cid = deliver(db)
    close_task(db, node)
    answer(db, f"[{cid}] First.")
    [row] = notified(activity(db), f"task:{node}")
    answer(db, f"[{cid}] Second.", "answer-2", "2099-01-03T00:00:00")
    with pytest.raises(HTTPException) as error:
        _mark_read(row, OTHER_USER)
    assert error.value.status_code == 404
    _mark_read(row)
    [left] = notified(activity(db), f"task:{node}")
    assert left["detail"]["unread"] == 1


def test_a_project_view_leaves_out_another_projects_closed_item(db):
    from api.attention import activity_lists

    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p1','P','t','t'),('p2','Q','t','t')")
    db.execute("UPDATE threads SET project_id='p1' WHERE id=?", (THREAD,))
    db.commit()
    node = add_task(db)
    post(f"task:{node}")
    close_task(db, node)
    answer(db, f"[{deliver(db)}] {WORDS}")
    assert [len(activity_lists(db, OWNER_USER, project_id=project, view="activity")[1]) for project in ("p1", "p2")] == [1, 0]


def test_the_unread_read_goes_through_the_index_from_the_comments_on_items(db):
    from infra.item_comment_replies import unread_sql

    plan = " / ".join(row[3] for row in db.execute(
        "EXPLAIN QUERY PLAN " + unread_sql(), (OWNER_USER, OWNER_USER)))
    assert not re.search(r"SCAN (a|c|i|m|chat_\w+|messages)\b", plan), plan


def test_the_unread_read_costs_the_same_however_many_chats_the_person_has(db):
    """Counted in the database's own steps, with no ANALYZE, as production runs it."""
    from infra.item_comment_replies import unread_replies

    node = add_task(db)
    post(f"task:{node}")
    answer(db, f"[{deliver(db)}] {WORDS}")

    def steps():
        taken, raw = [0], getattr(db, "_conn", db)

        def step():
            taken[0] += 1
            return 0

        raw.set_progress_handler(step, 1)
        try:
            assert list(unread_replies(db, OWNER_USER)) == [f"task:{node}"]
        finally:
            raw.set_progress_handler(None, 0)
        return taken[0]

    steps()  # the first read also counts preparing the statement
    before = steps()
    for index in range(50):
        own_thread(db, f"quiet-{index}")
    assert steps() == before


def _statements(db, run):
    seen = []
    raw = getattr(db, "_conn", db)
    raw.set_trace_callback(seen.append)
    try:
        result = run()
    finally:
        raw.set_trace_callback(None)
    return result, [sql for sql in seen if sql.lstrip().upper().startswith(("SELECT", "WITH"))]


def test_closed_items_are_read_together_however_many_there_are(db):
    from infra.activity_notifications import place_replies

    def closed(count, start):
        tags = []
        for index in range(start, start + count):
            decision = add_decision(db) if index % 2 else None
            key = f"decision:{decision['id']}" if decision else f"task:{add_task(db, f'Task {index}')}"
            post(key, f"box-{index}", id=f"key-{index}")
            tags.append(deliver(db, f"box-{index}"))
            if decision:
                _answer_decision(db, decision, f"a{index}")
            else:
                close_task(db, key.partition(":")[2])
        answer(db, "\n\n".join(f"[{tag}] {WORDS}" for tag in tags), f"answer-{start}", f"2099-01-0{1 + bool(start)}T00:00:00")

    closed(2, 0)
    two, few = _statements(db, lambda: place_replies(db, OWNER_USER, [], [], set()))
    closed(48, 2)
    fifty, many = _statements(db, lambda: place_replies(db, OWNER_USER, [], [], set()))
    assert (len(two), len(fifty)) == (2, 50)
    assert len(many) == len(few) <= 6, many


def test_the_batch_and_the_single_read_give_an_item_the_same_shape(db):
    from plans.commented_items import read_item, read_items

    keys = [f"task:{add_task(db, description='Bring it.')}", f"decision:{add_decision(db)['id']}"]
    together = read_items([*keys, "task:none", "decision:none", "other:1"], db=db)
    assert list(together) == keys
    assert together == {key: read_item(key, db=db) for key in keys}


# -- reading one item, open or closed

def read(key, user_id=OWNER_USER):
    from api.attention_items import _read_item

    return _read_item(key, user_id)


ACTABLE = {"revision", "allowed_actions", "actions", "hold_ids"}


def _answer_decision(db, decision, mutation_id="a1"):
    with write_transaction(db, scope="test_answer") as conn:
        decisions.answer(decision["id"], option_id="B", expected_revision=decision["revision"], mutation_id=mutation_id,
                         actor=PERSON, provenance="test", db=conn)


@pytest.mark.parametrize("state", ["accepted", "closed"])
def test_a_closed_task_reads_with_its_text(db, state):
    node = add_task(db, description="Bring your passport.")
    close_task(db, node, state)
    item = read(f"task:{node}")
    assert (item["key"], item["kind"], item["title"]) == (f"task:{node}", "task", "Sign the lease")
    assert item["detail"]["description"] == "Bring your passport."
    assert item["source"]["thread_id"] == THREAD
    assert not ACTABLE & (item.keys() | item["detail"].keys())


def test_an_answered_decision_reads_with_the_answer(db):
    decision = add_decision(db)
    _answer_decision(db, decision)
    item = read(f"decision:{decision['id']}")
    assert (item["title"], item["detail"]["answer"]["option_id"]) == (CONTENT["title"], "B")
    assert [option["label"] for option in item["detail"]["options"]] == ["Keep the joint account", "Open a new one"]
    assert not ACTABLE & (item.keys() | item["detail"].keys())


def test_a_withdrawn_decision_still_reads(db):
    decision = add_decision(db)
    with write_transaction(db, scope="test_withdraw") as conn:
        decisions.invalidate(decision["id"], expected_revision=decision["revision"], mutation_id="gone", actor=AGENT,
                             provenance="test", db=conn)
    item = read(f"decision:{decision['id']}")
    assert (item["title"], item["detail"]["answer"]) == (CONTENT["title"], None)


def test_an_item_the_person_cannot_have_is_not_found(db):
    own_thread(db, "stranger", OTHER_USER)
    archived, foreign = add_task(db), add_task(db, thread_id="stranger")
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET archived_at='2026-01-01' WHERE id=?", (archived,))
    db.commit()
    never_shown = draft_decision(db)
    for key in (f"task:{archived}", f"task:{foreign}", f"decision:{never_shown['id']}", f"task:{never_shown['node_id']}",
                "task:none", "decision:none", "review:x", ""):
        with pytest.raises(HTTPException) as error:
            read(key)
        assert (error.value.status_code, error.value.detail) == (404, "item not found"), key
