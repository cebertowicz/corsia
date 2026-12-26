"""document_open and doc_feedback_send say when they failed, whatever their first word.

Both answer in JSON, so the prefix rule read every answer as done (corsia#4149): a
refused open and feedback that is still undelivered now report failed themselves. A
link to give the user is document_open's working answer, so it still reads done.
"""

from __future__ import annotations

import json

import pytest

from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comment_acks, comment_recipients
from infra import presence, state
from infra.database import get_db
from infra.tool_result_errors import is_error_result, reported_failure
from registry import models as registry_models
from tests.test_artifact_tools_project_fence import two_projects, workspace  # noqa: F401 - fixtures
from tools.document_feedback import DocFeedbackSendTool
from tools.document_open import DocumentOpenTool
from tools.documents import DocCommentCreateTool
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
    ids = sorted(add_comment(db, artifact_id)[0]["id"] for _ in range(2))
    _stop_local_only(monkeypatch, "owner")
    refused = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(refused)
    assert answer["result"] == (
        f"Nothing was delivered. Comments {', '.join(ids)} to owner were not delivered: {REFUSED} Send them with "
        "delegate_send, which holds them for the person's approval, or send them to a local agent.")
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == (ids, True)
    assert answer["undelivered_batches"] == []
    _failed(refused)
    # The refusal is final, so a second send has nothing left to say.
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
    assert answer["result"].endswith("Send it with delegate_send, which holds it for the person's approval, or send it "
                                     "to a local agent. The rest of your feedback was delivered.")
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == ([reply["id"]], False)
    _done(partial)


TAG = 'reply again with "other" in tagged_agent_ids'
MESSAGE = 'send it to "other" with delegate_send'


def _stopped_reply(reply_id: str, why: str, step: str = MESSAGE) -> str:
    return (f"Comment {reply_id} to other was not delivered: other has {why} that comment thread. It stays on the "
            f"thread, unread by other. If other needs to see it, {step}.")


@pytest.mark.parametrize("on_roster", [True, False], ids=("agent", "worker"))
@pytest.mark.parametrize("why", ["left", "acknowledged"])
async def test_a_reply_its_recipient_no_longer_hears_says_why_and_how_to_bring_them_back(db, why, on_roster):
    """Replies stop for an agent that left the thread and for one that acknowledged it.

    A tag ends both, but only an agent on the roster can be tagged.
    """
    seed_thread(db, "other")
    if on_roster:
        db.execute("UPDATE threads SET agent_enabled=1,agent_responsibility='Venue' WHERE id='other'")
    artifact_id = seed_document(db, "other")
    root, _ = add_comment(db, artifact_id, author_id="other")
    reply, _ = add_comment(db, artifact_id, parent_id=root["id"])
    if why == "left":
        comment_recipients.leave(db, root, "other")
    else:
        comment_acks.record(db, root["id"], "other", "other", True)
    db.commit()
    sent = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    answer = json.loads(sent)
    step = TAG if on_roster else MESSAGE
    assert answer["result"] == f"Nothing was delivered. {_stopped_reply(reply['id'], why, step)}"
    assert (answer["withheld_comments"], answer["nothing_delivered"]) == ([reply["id"]], True)
    _failed(sent)
    # The tag works exactly when it is the step named, and then the reply arrives.
    tagged = await DocCommentCreateTool().execute(
        parent_id=root["id"], body="Once more", tagged_agent_ids=["other"], _thread_id="author")
    assert ("visible roster" in tagged) is not on_roster
    again = await DocFeedbackSendTool().execute(artifact_id=artifact_id, _thread_id="author")
    assert (json.loads(again)["result"] == "Feedback was delivered to the owner.") is on_roster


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
