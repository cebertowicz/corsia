"""A wake that leaves comments out names the call that reads them. Made exactly as written, it returns them."""

from __future__ import annotations

import ast
import asyncio
import json
import re

import pytest

from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_recipients, feedback_batches
from doceditor.writer_line_text import SINCE_LIMIT, wake_text
from infra.database import get_db
from tools.documents import DocCommentsListTool


@pytest.fixture
def page(isolated_db):
    db = get_db()
    for name in ("owner", "other"):
        seed_thread(db, name)
    yield db, seed_document(db, "owner")
    db.close()


def _threads_read(text: str) -> list[dict]:
    """Every thread the text's calls return, each call made as the agent would copy it."""
    calls = re.findall(r"doc_comments_list\([^)]*\)", text)
    assert calls, text
    threads = []
    for call in calls:
        arguments = {part.arg: ast.literal_eval(part.value) for part in ast.parse(call, mode="eval").body.keywords}
        result = asyncio.run(DocCommentsListTool().execute(**arguments, _thread_id="owner"))
        assert not result.startswith("Error"), f"{call} -> {result}"
        threads += json.loads(result)["comments"]
    return threads


def _person_threads(db, artifact_id: str, count: int) -> list[str]:
    """Threads the person replied on and tagged the owner in, delivered together, each with a long start."""
    roots = []
    for _ in range(count):
        root, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Person")
        db.execute("UPDATE doc_comments SET body=? WHERE id=?", ("prior " * 140, root["id"]))
        db.commit()
        roots.append(root["id"])
    feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    for root_id in roots:
        reply, feedback = add_comment(
            db, artifact_id, author_kind="user", author_id=None, author="Person", parent_id=root_id)
        comment_recipients.save_tags(db, reply, ["owner"])
        db.commit()
    feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    return roots


def _wake(db) -> dict:
    wake = db.execute(
        "SELECT content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:intent_input:%'").fetchone()
    return json.loads(wake[0].split("\n", 1)[1])


def test_a_writer_turn_names_a_call_that_reads_the_rest_of_the_thread(page):
    db, artifact_id = page
    root, _ = add_comment(db, artifact_id, author_id="other")
    replies = [add_comment(db, artifact_id, author_id="other", parent_id=root["id"])[0]["id"]
               for _ in range(SINCE_LIMIT + 1)]
    saved = {"root_id": root["id"], "artifact_id": artifact_id, "saved_at": root["created_at"], "ops": "[]",
             "agent_thread_id": "owner"}

    [thread] = _threads_read(wake_text(db, saved))

    assert thread["id"] == root["id"]
    assert [reply["id"] for reply in thread["replies"]] == replies


def test_a_tagged_reply_names_a_call_that_reads_the_earlier_comments(page):
    db, artifact_id = page
    root, _ = add_comment(db, artifact_id, author_id="other", body="old " * 500)
    reply, _ = add_comment(db, artifact_id, author_id="other", parent_id=root["id"])

    [thread] = _threads_read(comment_recipients.thread_context(db, reply, "owner"))

    assert thread["id"] == root["id"]
    assert thread["body"].startswith("old old")


def test_several_cut_threads_each_name_a_call_that_reads_them(page):
    db, artifact_id = page
    roots = _person_threads(db, artifact_id, 2)

    threads = _threads_read(_wake(db)["thread_context"])

    assert [thread["id"] for thread in threads] == roots


def test_more_cut_threads_than_the_wake_can_name_are_read_by_the_ids_it_shows(page):
    db, artifact_id = page
    roots = _person_threads(db, artifact_id, 30)

    wake = _wake(db)
    [call] = re.findall(r"doc_comments_list\([^)]*\)", wake["thread_context"])
    shown = re.findall(r"^Comment (\S+)$", wake["intent_input"]["words"], re.MULTILINE)

    assert shown
    threads = _threads_read(" ".join(call.replace("<id of the comment on it>", comment_id) for comment_id in shown))
    assert [thread["id"] for thread in threads] == roots[:len(shown)]
