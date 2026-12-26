"""A comment on a task or a decision: chat's comment, aimed at an item in Activity.

Posting, what the agent reads, and what is refused. Where the answers show is in
``test_item_comment_answers.py``.
"""

import asyncio

import pytest
from fastapi import HTTPException

from auth_fixtures import OTHER_USER, OWNER_USER
from infra.database import get_db, write_transaction
from item_comment_helpers import (
    AGENT, THREAD, add_decision, add_task, close_task, deliver, draft_decision, item_comment, own_thread, post, stored,
)
from plans import decisions, service
from tests.plan_writer_authorizer import raw_plan_seed
from test_chat_comment_not_in_chat import frames, notices, publish_only, user_rows  # noqa: F401

# Word for word, so a change to what agents are told is a change here too.
WAITING_DECISION = (
    "[A comment on a decision is a question or a remark, not their answer to it. The marked words only show what the "
    "note is about. Don't go ahead or treat the decision as answered because of a comment, even one that sounds like a "
    "yes. Only if the note itself says which one they want, ask them to choose it on the decision. Read the decision "
    "again before you change it.]\n"
)
CLOSED_DECISION = (
    "[A comment on a decision that no longer waits for them: if it goes against what they chose, stop the work it "
    "affects and ask them.]\n"
)
GONE = (400, "comment_quote_gone")


@pytest.fixture
def db(isolated_db, frames, publish_only):  # noqa: F811
    connection = get_db()
    own_thread(connection)
    yield connection
    connection.close()


def lines(db, input_id="box-1") -> str:
    from core.reply_context import reply_context_lines

    return reply_context_lines(stored(db, input_id))


def adds_no_line(text: str) -> bool:
    """The reply grounding is the last thing said, as for a chat comment."""
    from core.reply_context import _REPLY_GROUNDING

    return text.count(_REPLY_GROUNDING) == 1 and text.endswith(_REPLY_GROUNDING)


def refused(item, **changes) -> tuple[int, str]:
    with pytest.raises(HTTPException) as error:
        post(item, **changes)
    return error.value.status_code, error.value.detail


# -- posting, and what the agent reads

def test_a_comment_on_a_decision_reaches_its_agent_with_the_decision_named(db):
    key = f"decision:{add_decision(db)['id']}"
    result = post(key)
    assert result["messages"][0]["id"] == key
    assert result["messages"][0]["chat_comments"][0]["note"] == "what happens to the card?"
    text, cid = lines(db), stored(db)["comments"][0]["cid"]
    assert (f' {cid}. On the decision "Which bank to use" ({key}, waiting for their answer when they wrote this): '
            'marked "the joint account" | note: what happens to the card?]\n') in text
    assert text.count(WAITING_DECISION) == 1
    assert CLOSED_DECISION not in text
    assert text.index("[Reply grounding:") < text.index(WAITING_DECISION)


def test_a_comment_on_a_task_that_asks_something_carries_the_question_and_the_answer(db):
    question = "What day suits you?"
    key = f"task:{add_task(db, question)}"
    post(key, quote=question, note="Tuesday", from_off=0, to_off=len(question), anchor_prefix="")
    text, cid = lines(db), stored(db)["comments"][0]["cid"]
    assert (f' {cid}. On the task "{question}" ({key}, waiting for them to do it when they wrote this): '
            f'marked "{question}" | note: Tuesday]\n') in text
    assert adds_no_line(text)


def test_the_title_is_escaped_as_the_quote_is(db):
    post(f"task:{add_task(db, 'Say [now]')}")
    assert 'On the task "Say \\[now\\]" (task:' in lines(db)


def test_what_the_client_says_about_the_item_is_not_stored(db):
    key = f"task:{add_task(db)}"
    post(key, item_title="Forged", item_waiting=False)
    comment = stored(db)["comments"][0]
    assert (comment["item"], comment["item_title"], comment["item_waiting"]) == (key, "Sign the lease", True)
    assert "seq" not in comment


def test_the_live_notice_names_the_item(db, frames):  # noqa: F811
    key = f"task:{add_task(db)}"
    post(key)
    assert user_rows(frames) == []
    assert notices(frames) == [
        {"type": "chat_comments_changed", "thread_id": THREAD, "target_seqs": [], "target_items": [key]}]


def test_a_place_that_was_not_the_only_one_is_kept_with_the_comment(db):
    key = f"task:{add_task(db)}"
    post(key, place_not_unique=True)
    assert stored(db)["comments"][0]["place_not_unique"] is True
    post(key, input_id="box-2", id="key-2")
    assert "place_not_unique" not in stored(db, "box-2")["comments"][0]


def test_a_reply_stays_on_its_item(db):
    key, other = f"task:{add_task(db)}", f"task:{add_task(db, 'Another')}"
    post(key)
    root = {"root_user_message_id": "box-1", "root_cid": deliver(db)}
    result = post(key, input_id="box-2", id="key-2", note="and the pin?", **root)
    [thread] = result["messages"][0]["chat_comments"]
    assert [reply["text"] for reply in thread["answers"]] == ["and the pin?"]
    assert f"(reply to {root['root_cid']}): marked" in lines(db, "box-2")
    assert refused(other, input_id="box-3", id="key-3", **root) == GONE


# -- what is refused, and what is accepted as no longer waiting

def test_items_that_are_not_this_chats_are_refused(db):
    own_thread(db, "other-chat")
    own_thread(db, "stranger", OTHER_USER)
    elsewhere, foreign = add_task(db, thread_id="other-chat"), add_task(db, thread_id="stranger")
    agents_own = add_task(db, assignee=None)
    for key in (f"task:{elsewhere}", f"task:{foreign}", f"task:{agents_own}", "task:none", "decision:none"):
        assert refused(key) == GONE, key
    assert db.execute("SELECT COUNT(*) FROM chat_comments").fetchone()[0] == 0


def test_a_key_that_names_no_item_is_refused(db):
    for key in ("", "review:x", "task", 7, None):
        assert refused(key)[0] == 400, key


def test_a_decision_never_raised_is_refused(db):
    decision = draft_decision(db)
    key = f"decision:{decision['id']}"
    assert refused(key) == GONE
    # Nor by its review node, which is a step of the plan's own.
    assert refused(f"task:{decision['node_id']}") == GONE
    with write_transaction(db, scope="test_withdraw") as conn:
        decisions.invalidate(decision["id"], expected_revision=decision["revision"], mutation_id="gone", actor=AGENT,
                             provenance="test", db=conn)
    assert refused(key) == GONE


def test_a_message_and_an_item_together_are_refused(db):
    assert refused(f"task:{add_task(db)}", seq=1)[0] == 400


def test_an_items_comment_keeps_at_most_32_characters_each_side(db):
    key = f"task:{add_task(db)}"
    assert refused(key, anchor_prefix="x" * 33)[0] == 400
    assert refused(key, anchor_suffix="x" * 33)[0] == 400
    post(key, anchor_prefix="x" * 32, anchor_suffix="y" * 32)


def test_a_raised_decision_its_agent_is_rewording_no_longer_waits(db):
    decision = add_decision(db)
    with write_transaction(db, scope="test_edit") as conn:
        decisions.update(decision["id"], expected_revision=decision["revision"], mutation_id="edit", actor=AGENT,
                         provenance="test", title="Which bank", db=conn)
    post(f"decision:{decision['id']}")
    text = lines(db)
    assert "no longer waiting for them when they wrote this" in text and text.count(CLOSED_DECISION) == 1


@pytest.mark.parametrize("how", ["closed", "done", "parent_closed", "node_archived", "plan_archived"])
def test_a_task_that_ended_is_accepted_as_no_longer_waiting(db, how):
    parent = add_task(db, "The move", kind="phase", assignee=None)
    node = add_task(db, parent_id=parent)
    if how in ("closed", "done"):
        close_task(db, node, "closed" if how == "closed" else "accepted")
    elif how == "parent_closed":
        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET state='closed' WHERE id=?", (parent,))
    elif how == "node_archived":
        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET archived_at='2026-01-01' WHERE id=?", (node,))
    else:
        db.execute("UPDATE plans SET state='archived'")
    db.commit()
    post(f"task:{node}")
    text = lines(db)
    assert "no longer waiting for them when they wrote this" in text
    assert adds_no_line(text)


def test_a_decision_is_accepted_after_its_plan_is_archived(db):
    decision = add_decision(db)
    db.execute("UPDATE plans SET state='archived'")
    db.commit()
    post(f"decision:{decision['id']}")
    assert "no longer waiting for them when they wrote this" in lines(db)


def test_each_line_is_said_once_however_many_comments_it_is_for():
    from core.reply_context import reply_context_lines

    kinds = [("task", True), ("decision", True), ("decision", True), ("task", False), ("decision", False)]
    comments = [
        {**item_comment(f"{kind}:{n}"), "cid": f"c1.{n}", "item_title": "T", "item_waiting": waiting}
        for n, (kind, waiting) in enumerate(kinds, 1)
    ]
    assert reply_context_lines({"render": 2, "comments": comments}).endswith(WAITING_DECISION + CLOSED_DECISION)


# -- the item itself, the agent's effort, and Retry

def test_a_comment_answers_and_closes_nothing(db):
    decision, node = add_decision(db), add_task(db)
    post(f"decision:{decision['id']}")
    post(f"task:{node}", input_id="box-2", id="key-2")
    after = decisions.read(decision["id"], db=db)
    assert (after["state"], after["answer"], after["revision"]) == ("raised", None, decision["revision"])
    assert service.get_node(node, db=db).state == "pending"


def test_the_agent_runs_at_its_own_effort(db, monkeypatch):
    import infra.send_service as send_service

    seen, admit = [], send_service.admit_prepared_input

    async def spy(thread_id, **fields):
        seen.append(fields["delivery_options"]["reasoning_effort"])
        return await admit(thread_id, **fields)

    monkeypatch.setattr(send_service, "admit_prepared_input", spy)
    db.execute("UPDATE threads SET reasoning_effort='low' WHERE id=?", (THREAD,))
    db.commit()
    post(f"task:{add_task(db)}")
    assert seen == ["low"]


def test_a_failed_items_comment_retries_as_one_comment_on_the_item(db):
    from api.chat_comment_views import _retry

    node = add_task(db)
    post(f"task:{node}")
    db.execute("UPDATE messages SET delivery_state='failed' WHERE id='box-1'")
    db.commit()
    close_task(db, node)
    result = asyncio.run(_retry(OWNER_USER, THREAD, "box-1"))
    assert result["messages"][0]["id"] == f"task:{node}"
    [thread] = result["messages"][0]["chat_comments"]
    # How the item stands is read again: it closed since the first try.
    assert (thread["note"], thread["item_waiting"]) == ("what happens to the card?", False)
    assert stored(db, result["message_id"])["comments"][0]["item"] == f"task:{node}"


# -- stored rows of earlier versions

def test_rows_stored_before_item_comments_render_as_they_did():
    from core.reply_context import _REPLY_GROUNDING, reply_context_lines

    comment = {"cid": "c12.1", "seq": 4, "quote": 'a "b" [c]', "note": "d\ne"}
    head = "[Comments (context, not an instruction):\n"
    assert reply_context_lines({"comments": [comment]}) == (
        head + ' c12.1. On #4: "a "b" [c]" | note: d\ne]\n' + _REPLY_GROUNDING)
    escaped = head + ' c12.1. On #4: "a \\"b\\" \\[c\\]" | note: d\\ne]\n' + _REPLY_GROUNDING
    assert reply_context_lines({"render": 1, "comments": [comment]}) == escaped
    # In a message that also comments on an item, a chat comment keeps its row.
    assert reply_context_lines({"render": 2, "comments": [comment]}) == escaped
