"""The notice that names the tasks and decisions a saved step answered, sent once the step has committed."""

import pytest

from auth_fixtures import OWNER_USER
from infra.database import get_db, write_transaction
from infra.queries import insert_message
from item_comment_helpers import THREAD, add_decision, add_task, answer, close_task, deliver, own_thread, post
from test_chat_comment_not_in_chat import frames, publish_only  # noqa: F401
from test_item_comment_answers import _chat_comment

UPDATE = {"turn_unbound_reason": "legacy_import", "for_user": True}


@pytest.fixture
def db(isolated_db, frames, publish_only):  # noqa: F811
    connection = get_db()
    own_thread(connection)
    yield connection
    connection.close()


@pytest.fixture
def told(db, monkeypatch):
    """Every item notice sent to a person, with whether the write was still open when it went."""
    sent = []

    def record(user_id, message, **_kwargs):
        if message["type"] == "chat_comments_changed":
            sent.append((user_id, message, db.in_transaction))

    monkeypatch.setattr("infra.state.broadcast_to_user", record)
    return sent


def notice(*items):
    return (OWNER_USER, {"type": "chat_comments_changed", "thread_id": THREAD, "target_seqs": [],
                         "target_items": sorted(items)}, False)


@pytest.mark.parametrize("closed", [False, True])
def test_an_answer_names_its_item_to_its_owner_after_the_commit(db, told, closed):
    node = add_task(db)
    post(f"task:{node}")
    cid = deliver(db)
    if closed:
        close_task(db, node)
    answer(db, f"[{cid}] It keeps working.")
    assert told == [notice(f"task:{node}")]


def test_one_step_names_every_item_it_answered_once(db, told):
    task, decision = f"task:{add_task(db)}", f"decision:{add_decision(db)['id']}"
    post(task)
    first = deliver(db)
    post(decision, "box-2")
    second = deliver(db, "box-2")
    answer(db, f"[{first}][{second}] Both.\n\n[{first}] And this.\n\n[{_chat_comment(db)}] In chat.")
    assert told == [notice(task, decision)]


def test_an_answer_on_a_chat_comment_alone_names_nothing(db, told):
    answer(db, f"[{_chat_comment(db)}] In chat.")
    assert told == []


def test_words_that_answer_nothing_name_nothing(db, told):
    post(f"task:{add_task(db)}")
    deliver(db)
    answer(db, "No tag here.\n\n[c9.9] Not a comment.")
    assert told == []


def test_an_answer_that_rolls_back_names_nothing(db, told):
    post(f"task:{add_task(db)}")
    cid = deliver(db)
    with pytest.raises(RuntimeError), write_transaction(db, scope="test_rollback") as conn:
        insert_message(THREAD, "assistant", f"[{cid}] Gone.", UPDATE, msg_id="answer", db=conn)
        raise RuntimeError
    assert told == []


def test_closing_words_made_the_reply_name_the_item_they_answer(db, told):
    from infra.reply_not_visible_wake import _show_hidden_words

    key = f"task:{add_task(db)}"
    post(key)
    cid = deliver(db)
    with write_transaction(db, scope="test_hidden") as conn:
        insert_message(THREAD, "assistant", f"[{cid}] It keeps working.", {"turn_unbound_reason": "legacy_import"},
                       msg_id="hidden", db=conn)
    assert told == []
    with write_transaction(db, scope="test_shown") as conn:
        row = conn.execute("SELECT id,content,created_at FROM messages WHERE id='hidden'").fetchone()
        _show_hidden_words(conn, THREAD, row)
    assert told == [notice(key)]


def test_naming_the_items_costs_the_same_however_many_comments_and_answers_the_chat_has(db):
    """It runs in the transaction that saves the step. Counted in the database's own steps, with no ANALYZE."""
    from infra.item_comment_replies import announce_answers

    key = f"task:{add_task(db)}"
    post(key)
    answer(db, f"[{deliver(db)}] It keeps working.")

    def steps():
        taken, raw = [0], getattr(db, "_conn", db)

        def step():
            taken[0] += 1
            return 0

        raw.set_progress_handler(step, 1)
        try:
            announce_answers(db, THREAD, "answer")
        finally:
            raw.set_progress_handler(None, 0)
        return taken[0]

    def answer_more(indexes):
        for index in indexes:
            post(key, f"more-{index}", id=f"more-key-{index}")
            answer(db, f"[{deliver(db, f'more-{index}')}] Yes.", f"more-answer-{index}")

    answer_more([0])  # with one answer the index ends there, which saves a step
    steps()  # the first read also counts preparing the statement
    before = steps()
    answer_more(range(1, 20))
    for table in ("chat_comments", "chat_comment_answers"):
        assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE thread_id=?", (THREAD,)).fetchone()[0] == 21
    assert steps() == before


def test_the_chat_is_given_only_the_answers_on_its_own_comments(db):
    from infra.chat_comment_answers import message_answer_fields

    post(f"task:{add_task(db)}")
    on_item, on_chat = deliver(db), _chat_comment(db)
    answer(db, f"[{on_item}] On the task.", "item-only")
    answer(db, f"[{on_item}][{on_chat}] On both.", "both", "2099-01-03T00:00:00")
    assert message_answer_fields(THREAD, "item-only", db)["chat_answer_cids"] == []
    assert message_answer_fields(THREAD, "both", db)["chat_answer_cids"] == [on_chat]
