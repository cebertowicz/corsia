"""What doc_feedback_send answers when comments it was asked to send are held back."""

from __future__ import annotations

import json

import pytest

from doc_feedback_helpers import add_comment, batches, seed_document, seed_thread
from doceditor import comment_recipients
from infra import local_only
from infra.database import get_db, write_transaction
from infra.tool_result_errors import ToolResultText

pytestmark = pytest.mark.asyncio


@pytest.fixture
def db(isolated_db, monkeypatch):
    """An owner on a cloud model, an author, and a third agent; every model counts as a cloud one."""
    async def drive_threads(_thread_ids):
        return None

    monkeypatch.setattr("plans.public.drive_threads", drive_threads)
    monkeypatch.setattr(local_only, "_is_cloud", lambda _selector, **_kwargs: True)
    connection = get_db()
    for name in ("owner", "author", "third"):
        seed_thread(connection, name)
    connection.commit()
    yield connection
    connection.close()


def _make_author_local_only(db) -> None:
    db.execute("UPDATE threads SET local_only=1 WHERE id='author'")
    db.commit()


async def _send(artifact_id: str) -> tuple[dict, bool]:
    """The tool's answer, and whether the call reads as failed."""
    from tools.document_feedback import DocFeedbackSendTool

    answer = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert isinstance(answer, ToolResultText), answer
    return json.loads(answer), answer.failed


async def test_every_comment_refused_says_so_and_reads_as_failed(db):
    artifact_id = seed_document(db, "owner")
    first, _ = add_comment(db, artifact_id)
    second, _ = add_comment(db, artifact_id)
    _make_author_local_only(db)

    answer, failed = await _send(artifact_id)

    text = answer["result"]
    assert text.startswith("The feedback was not delivered.")
    assert first["id"] in text and second["id"] in text
    # One reason for both, with what can still reach the owner.
    assert text.count("owner is cloud-bound or has no model selected") == 1
    assert "Send it with delegate_send" in text
    assert failed and answer["woken"] == [] and answer["undelivered_batches"] == []
    # The batch still settles as empty, so there is nothing left to retry.
    assert [(b["state"], b["delivery_outcome"]) for b in batches(db)] == [("delivered", "empty")]
    again, failed = await _send(artifact_id)
    assert again["result"] == "Nothing was pending for this document." and not failed


async def test_a_comment_that_missed_one_recipient_names_the_one_it_missed(db, monkeypatch):
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="third")
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    # The owner counts as local and still gets the reply; the thread's other agent doesn't.
    monkeypatch.setattr(local_only, "send_needs_hold", lambda _sender, recipient, **_kwargs: recipient["id"] == "third")

    answer, failed = await _send(artifact_id)

    text = answer["result"]
    assert text.startswith("Part of the feedback was delivered.")
    assert reply["id"] in text and "third is cloud-bound" in text and "owner is cloud-bound" not in text
    assert not failed and answer["woken"] == ["owner"]


async def _reply_to_a_thread_the_owner_left(db, artifact_id: str, **root_author) -> str:
    root, _ = add_comment(db, artifact_id, **root_author)
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    with write_transaction(db, scope="test_leave") as connection:
        comment_recipients.leave(connection, root, "owner")
    return reply["id"]


async def test_a_reply_its_only_recipient_left_is_not_called_delivered(db):
    artifact_id = seed_document(db, "owner")
    reply_id = await _reply_to_a_thread_the_owner_left(db, artifact_id, author_id="owner")

    answer, failed = await _send(artifact_id)

    assert answer["result"] == (
        f"The feedback was not delivered. Comment {reply_id}: owner has left or acknowledged that "
        "comment thread, so the reply wasn't delivered."
    )
    assert failed and answer["woken"] == []


async def test_a_left_thread_is_the_reason_given_when_the_author_is_local_only_too(db):
    artifact_id = seed_document(db, "owner")
    reply_id = await _reply_to_a_thread_the_owner_left(db, artifact_id, author_id="owner")
    _make_author_local_only(db)

    answer, failed = await _send(artifact_id)

    assert f"Comment {reply_id}: owner has left or acknowledged" in answer["result"]
    assert "cloud-bound" not in answer["result"] and "delegate_send" not in answer["result"]
    assert failed


async def test_a_tagged_reply_beside_a_dropped_one_does_not_hide_why_it_was_dropped(db):
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="owner")
    dropped, _ = add_comment(db, artifact_id, parent_id=root["id"])
    tagged, _ = add_comment(db, artifact_id, parent_id=root["id"])
    with write_transaction(db, scope="test_leave") as connection:
        comment_recipients.leave(connection, root, "owner")
        comment_recipients.save_tags(connection, tagged, ["owner"])

    answer, failed = await _send(artifact_id)

    assert answer["result"].startswith(f"Part of the feedback was delivered. Comment {dropped['id']}: owner has left")
    assert tagged["id"] not in answer["result"] and not failed


async def test_a_reply_the_person_still_gets_is_partly_delivered(db):
    artifact_id = seed_document(db, "owner")
    reply_id = await _reply_to_a_thread_the_owner_left(db, artifact_id, author_kind="user", author_id=None)

    answer, failed = await _send(artifact_id)

    assert answer["result"].startswith(f"Part of the feedback was delivered. Comment {reply_id}: owner has left")
    assert not failed


async def test_a_retryable_failure_beside_a_refusal_reports_both(db, monkeypatch):
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="third")
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    monkeypatch.setattr(local_only, "send_needs_hold", lambda _sender, recipient, **_kwargs: recipient["id"] == "third")
    db.execute("UPDATE threads SET model='missing/model' WHERE id='owner'")
    db.commit()

    answer, failed = await _send(artifact_id)

    text = answer["result"]
    assert text.startswith("Feedback is still undelivered: owner unaddressable. Retry with doc_feedback_send")
    assert f"Comment {reply['id']}: third is cloud-bound" in text
    assert failed and len(answer["undelivered_batches"]) == 1


async def test_a_full_delivery_answers_as_before(db):
    artifact_id = seed_document(db, "owner")
    add_comment(db, artifact_id)

    answer, failed = await _send(artifact_id)

    assert answer["result"] == "Feedback was delivered to the owner."
    assert not failed and answer["woken"] == ["owner"]
