"""document_open and doc_feedback_send say when they failed, whatever their first word.

Both answer in JSON, so the prefix rule read every answer as done (corsia#4149): a
refused open and feedback that is still undelivered now report failed themselves. A
link to give the user is document_open's working answer, so it still reads done.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from core.artifact_review_fork_kind import REVIEW_TOOL_ALLOWLIST
from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_acks, comment_recipients
from infra import presence, state
from infra.database import get_db
from infra.tool_result_errors import is_error_result, reported_failure
from registry import models as registry_models
from test_doc_edit_feedback import _edit
from test_doc_review_requests import request
from tests.test_artifact_tools_project_fence import two_projects, workspace  # noqa: F401 - fixtures
from tools.delegate_send import DelegateSendTool
from tools.document_feedback import DocFeedbackSendTool
from tools.document_open import DocumentOpenTool
from tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio

_HINT = "Analyze the error above"


def _failed(result: str) -> None:
    assert reported_failure(result) is True
    assert is_error_result(result)


def _done(result: str) -> None:
    assert reported_failure(result) is False
    assert not is_error_result(result)


@pytest.fixture
def db(isolated_db, monkeypatch):
    async def drive_threads(_thread_ids):
        return None

    monkeypatch.setattr("plans.public.drive_threads", drive_threads)
    connection = get_db()
    seed_thread(connection, "owner")
    seed_thread(connection, "author")
    connection.commit()
    yield connection
    connection.close()


def _seen(monkeypatch, verdict: str, sessions: frozenset[str], already_open: bool = False, sent: int = 1) -> None:
    monkeypatch.setattr(
        presence, "document_open_snapshot",
        lambda *_args: presence.DocumentOpenSnapshot(verdict, sessions, already_open),
    )
    monkeypatch.setattr(state, "send_to_thread_sessions", lambda *_args: sent)


async def test_a_refused_open_is_failed(db):
    missing = await DocumentOpenTool().execute(artifact_id="no-such-artifact", _thread_id="owner")
    assert json.loads(missing) == {"outcome": "refused", "reason": "not_found"}
    _failed(missing)

    image = registry_models.register_artifact(
        integration="local", type="image", external_id="/workspace/shared/plot.png", parent_thread_id="owner",
        title="plot.png", path="/workspace/shared/plot.png", metadata={"zone": "workspace"}, db=db,
    )
    db.commit()
    not_a_document = await DocumentOpenTool().execute(artifact_id=str(image["id"]), _thread_id="owner")
    assert json.loads(not_a_document) == {"outcome": "refused", "reason": "not_a_document"}
    _failed(not_a_document)

    artifact_id = seed_document(db, "owner")
    db.execute("UPDATE threads SET user_id='someone-else' WHERE id='author'")
    db.commit()
    no_access = await DocumentOpenTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert json.loads(no_access) == {"outcome": "refused", "reason": "no_access", "message": "Artifact not found"}
    _failed(no_access)


async def test_an_open_refused_for_another_projects_file_is_failed(two_projects):  # noqa: F811 - the imported fixture
    path = two_projects / "projects" / "beta" / "working" / "notes.md"
    result = await DocumentOpenTool(two_projects).execute(path=str(path), _thread_id="alpha-agent")
    answer = json.loads(result)
    assert (answer["outcome"], answer["reason"]) == ("refused", "no_access")
    assert "is in project `beta`, outside your scope." in answer["message"]
    _failed(result)


@pytest.mark.parametrize("seen, outcome", [
    (("away", frozenset()), "link"),
    (("unknown", frozenset()), "link"),
    (("here", frozenset()), "link"),
    (("here", frozenset({"session"}), False, 0), "link"),
    (("here", frozenset({"session"}), True), "already_open"),
    (("here", frozenset({"session"})), "requested"),
], ids=("user-left", "view-unknown", "cannot-show", "delivery-lost", "already-open", "requested"))
async def test_a_link_or_an_open_is_done(db, monkeypatch, seen, outcome):
    artifact_id = seed_document(db, "owner")
    _seen(monkeypatch, *seen)
    result = await DocumentOpenTool().execute(artifact_id=artifact_id, _thread_id="owner")
    assert json.loads(result)["outcome"] == outcome
    _done(result)


async def test_feedback_still_undelivered_is_failed(db):
    db.execute("UPDATE threads SET model='missing/model' WHERE id='owner'")
    artifact_id = seed_document(db, "owner")
    add_comment(db, artifact_id, submit=True)
    result = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert json.loads(result)["result"].startswith("Feedback is still undelivered: owner unaddressable.")
    _failed(result)


async def test_delivered_feedback_and_nothing_pending_are_done(db):
    artifact_id = seed_document(db, "owner")
    add_comment(db, artifact_id)
    delivered = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert json.loads(delivered)["result"] == "Feedback was delivered to the owner."
    _done(delivered)
    nothing = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert json.loads(nothing)["result"] == "Nothing was pending for this document."
    _done(nothing)


def _stop_local_only(monkeypatch, *cloud: str) -> None:
    """Local only stops the author's comments to these recipients from now on."""
    monkeypatch.setattr(
        "infra.local_only.send_needs_hold", lambda _sender, recipient, **_kwargs: recipient["id"] in cloud)


REFUSED = "owner is cloud-bound or has no model selected, and Local only applies to this chat or project."


async def test_feedback_refused_as_local_only_is_failed_and_says_so(db, monkeypatch):
    artifact_id = seed_document(db, "owner")
    ids = [add_comment(db, artifact_id)[0]["id"] for _ in range(2)]  # named oldest first
    _stop_local_only(monkeypatch, "owner")
    refused = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(refused)
    assert answer["result"] == (
        f"Nothing was delivered. Comments {', '.join(ids)} to owner were not delivered: {REFUSED} They stay on "
        "the document, unread by owner. They won't be delivered later, even if you send feedback again or owner "
        "changes model. "
        'Send them to "owner" with delegate_send, which holds them for the person\'s '
        "approval, or send them to a local agent.")
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == (ids, True)
    assert answer["undelivered_batches"] == []
    _failed(refused)
    # The refusal is final: a second send has nothing left, before and after the owner moves to a local model.
    for cloud in ("owner",), ():
        _stop_local_only(monkeypatch, *cloud)
        again = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
        assert json.loads(again)["result"] == "Nothing was pending for this document."
        _done(again)


async def test_a_partly_refused_send_is_done_and_says_first_what_was_left_out(db, monkeypatch):
    seed_thread(db, "other")
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="other")
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    db.commit()
    _stop_local_only(monkeypatch, "other")
    partial = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(partial)
    assert answer["result"].startswith(f"Comment {reply['id']} to other was not delivered: other is cloud-bound")
    assert answer["result"].endswith(
        "It stays on the document, unread by other. It won't be delivered later, even if you send feedback again "
        "or other changes model. "
        'Send it to "other" with delegate_send, which holds it for the '
        "person's approval, or send it to a local agent. The rest of your feedback was delivered.")
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == ([reply["id"]], False)
    _done(partial)


MESSAGE = ' If other needs to see it, send it to "other" with delegate_send.'


def _stopped_reply(reply_id: str, why: str, step: str = MESSAGE) -> str:
    return (f"Comment {reply_id} to other was not delivered: other has {why} that comment thread. It stays on the "
            f"thread, unread by other.{step}")


def _reply_to_other(db, owner_id: str = "other") -> tuple[str, dict, dict]:
    """A document, and this author's unsent reply in a thread ``other`` started on it."""
    seed_thread(db, "other")
    artifact_id = seed_document(db, owner_id)
    root, _ = add_comment(db, artifact_id, author_id="other")
    reply, _ = add_comment(db, artifact_id, author_id="author", parent_id=root["id"])
    db.commit()
    return artifact_id, root, reply


@pytest.mark.parametrize("why", ["left", "acknowledged"])
async def test_a_reply_its_recipient_no_longer_hears_says_why_and_the_named_send_is_taken(db, monkeypatch, why):
    """Replies stop for an agent that left the thread and for one that acknowledged it."""
    artifact_id, root, reply = _reply_to_other(db)
    if why == "left":
        comment_recipients.leave(db, root, "other")
    else:
        comment_acks.record(db, root["id"], "other", "other", True)
    db.commit()
    sent = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(sent)
    assert answer["result"] == f"Nothing was delivered. {_stopped_reply(reply['id'], why)}"
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == ([reply["id"]], True)
    _failed(sent)

    received = []

    async def _receive(thread_id, _row, _text, **_kwargs):
        received.append(thread_id)
        return SimpleNamespace(driver="turn_engine", duplicate=False)

    monkeypatch.setattr("tools.delegation.send_thread_input", _receive)
    message = await DelegateSendTool().execute("other", reply["body"], _thread_id="author")
    assert json.loads(message)["ok"] is True and received == ["other"]


@pytest.mark.parametrize("why", ["left", "local_only"])
@pytest.mark.parametrize("change", [
    "UPDATE threads SET project_id='beta' WHERE id='other'",
    "UPDATE threads SET user_id='second-person' WHERE id='other'",
    "UPDATE threads SET lifecycle_state='archived',archived_reason='user',archived_at='t' WHERE id='other'",
], ids=("another-project", "another-person", "archived"))
async def test_no_step_is_named_when_a_message_would_be_refused(db, monkeypatch, why, change):
    artifact_id, root, reply = _reply_to_other(db, owner_id="author")
    if why == "left":
        comment_recipients.leave(db, root, "other")
    else:
        _stop_local_only(monkeypatch, "other")
    db.execute(change)
    db.commit()
    message = await DelegateSendTool().execute("other", reply["body"], _thread_id="author")
    assert message.startswith("Error")
    answer = json.loads(await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author"))
    assert "delegate_send" not in answer["result"]
    if why == "left":
        assert answer["result"] == f"Nothing was delivered. {_stopped_reply(reply['id'], why, '')}"
    elif "unread by" in answer["result"]:
        assert answer["result"].endswith(
            "It stays on the document, unread by other. It won't be delivered later, even if you send feedback "
            "again or other changes model.")


@pytest.mark.parametrize("why", ["left", "local_only"])
async def test_a_review_fork_is_not_told_to_use_a_tool_it_lacks(db, monkeypatch, why):
    """A fork has no delegate_send, and its request closes with this send, so it can't comment again either."""
    seed_thread(db, "requester")
    db.execute("UPDATE threads SET agent_enabled=1,agent_responsibility='Review documents'")
    artifact_id, root, reply = _reply_to_other(db)
    review = request(db, artifact_id, reviewer="author")
    if why == "left":
        comment_recipients.leave(db, root, "other")
    else:
        _stop_local_only(monkeypatch, "other")
    db.commit()
    sent = await DocFeedbackSendTool().execute(
        artifact_id=artifact_id, _thread_id="author", _review_request_id=review["id"])
    answer = json.loads(sent)
    assert "delegate_send" not in REVIEW_TOOL_ALLOWLIST and "delegate_send" not in answer["result"]
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == ([reply["id"]], True)
    _failed(sent)


@pytest.mark.parametrize("put_back, result", [
    (True, "Nothing was pending for this document."),
    (False, "Feedback was delivered to the owner."),
], ids=("put-back", "kept"))
async def test_an_edit_that_was_put_back_is_not_reported_as_delivered(db, put_back, result):
    artifact_id = seed_document(db, "owner")
    batch_id = _edit(db, artifact_id, b"A\n", b"B\n")
    if put_back:
        _edit(db, artifact_id, b"B\n", b"A\n", at="2026-09-30T08:00:01+00:00")
    sent = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert json.loads(sent)["result"] == result
    _done(sent)
    outcome = db.execute("SELECT delivery_outcome FROM doc_feedback_batches WHERE id=?", (batch_id,)).fetchone()[0]
    assert outcome == ("empty" if put_back else "node")


async def test_a_send_with_comments_left_out_and_others_waiting_names_both(db):
    """A retry can't help the comment that was left out, so it isn't folded into the retry sentence."""
    seed_thread(db, "other")
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_id="other")
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    comment_recipients.leave(db, root, "other")
    db.execute("UPDATE threads SET model='missing/model' WHERE id='owner'")
    db.commit()
    sent = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(sent)
    assert answer["result"] == (
        f"{_stopped_reply(reply['id'], 'left')} Other feedback is still undelivered: owner unaddressable. Retry with "
        "doc_feedback_send once the owner can receive it.")
    assert answer["withheld_comments"] == [reply["id"]] and len(answer["undelivered_batches"]) == 1
    _failed(sent)


async def test_through_the_registry_a_failed_answer_gains_no_generic_hint(db, monkeypatch):
    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    registry = ToolRegistry()
    registry.register(DocumentOpenTool())
    registry.register(DocFeedbackSendTool())
    db.execute("UPDATE threads SET model='missing/model' WHERE id='owner'")
    artifact_id = seed_document(db, "owner")
    add_comment(db, artifact_id, submit=True)

    async def _context(self):
        return {"id": "author", "project_id": None}, None

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)

    refused = await registry.execute("document_open", {"artifact_id": "no-such-artifact"})
    _failed(refused)
    assert refused.startswith('{"outcome": "refused", "reason": "not_found"}')
    assert _HINT not in refused

    undelivered = await registry.execute("doc_feedback_send", {"artifact_id": artifact_id})
    _failed(undelivered)
    assert _HINT not in undelivered
    assert json.loads(undelivered)["undelivered_batches"][0]["undelivered_reason"] == "owner_unaddressable"
