"""draft_withdraw: the conversation that saved an unsent draft takes it back.

Drafts are saved by the real ``email_draft`` tool against the ``MockTransport`` Gmail of ``test_google_email``,
and the person's Don't send and Send now run through their real routes, so every row here has a real producer.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from api.email_drafts import dont_send
from infra.activity_draft_rows import draft_rows
from infra.database import get_db
from tests.test_email_drafts_api import _artifact, _owner, _shown
from tests.test_email_send_now import _open_asks, _review_ask
from tests.test_google_email import (  # noqa: F401  (fixtures)
    _draft, _row, client_file, conductor, google, mail as mail,
)
from tools.action_drafts import DraftError, claim_for_send, discard_draft, mark_sent, withdraw_draft
from tools.draft_withdraw import DraftWithdrawTool
from tools.reviewed_drafts import draft_lock

NOT_FOUND = "Error: There is no draft with that id in this conversation; you can only withdraw drafts you saved."
SENDING = "Error: That draft is being sent or its send is unconfirmed, so it can't be withdrawn."
SENT = "Error: That draft was already sent, so it can't be withdrawn."
PERSON = "Error: The person already chose Don't send on that draft."


async def _withdraw(thread: str, draft_id: str, **extra) -> str:
    return await DraftWithdrawTool().execute(draft_id=draft_id, _thread_id=thread, **extra)


# --- tools.action_drafts.withdraw_draft --------------------------------------------------------


@pytest.mark.asyncio
async def test_withdraw_draft_moves_open_to_discarded_by_the_agent(mail):
    saved = await _draft(mail)
    withdraw_draft(saved["draft_id"], mail.thread)
    row = _row(saved["draft_id"])
    assert (row["state"], row["discarded_by"]) == ("discarded", "agent")


@pytest.mark.asyncio
async def test_withdraw_draft_refuses_another_conversation(mail):
    saved = await _draft(mail)
    with pytest.raises(DraftError):
        withdraw_draft(saved["draft_id"], "someone-elses-thread")
    row = _row(saved["draft_id"])
    assert (row["state"], row["discarded_by"]) == ("open", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", ["sending", "sent", "person", "agent"])
async def test_withdraw_draft_only_moves_an_open_draft(mail, closing):
    saved = await _draft(mail)
    draft_id = saved["draft_id"]
    if closing in ("sending", "sent"):
        claim_for_send(_row(draft_id), (mail.workspace / saved["path"]).read_bytes())
    if closing == "sent":
        mark_sent(draft_id, "ext-1")
    if closing == "person":
        discard_draft(draft_id)
    if closing == "agent":
        withdraw_draft(draft_id, mail.thread)
    before = _row(draft_id)
    with pytest.raises(DraftError):
        withdraw_draft(draft_id, mail.thread)
    assert _row(draft_id) == before


@pytest.mark.asyncio
async def test_the_persons_dont_send_records_the_person(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    saved = await _draft(mail)
    assert await dont_send(_artifact(saved), _owner(mail.thread)) == {"state": "discarded"}
    row = _row(saved["draft_id"])
    assert (row["state"], row["discarded_by"]) == ("discarded", "person")


@pytest.mark.asyncio
async def test_discard_draft_writes_person(mail):
    saved = await _draft(mail)
    discard_draft(saved["draft_id"])
    assert _row(saved["draft_id"])["discarded_by"] == "person"


@pytest.mark.asyncio
async def test_a_draft_that_is_not_discarded_has_no_closer(mail):
    saved = await _draft(mail)
    assert _row(saved["draft_id"])["discarded_by"] is None
    claim_for_send(_row(saved["draft_id"]), (mail.workspace / saved["path"]).read_bytes())
    mark_sent(saved["draft_id"], "ext-1")
    assert _row(saved["draft_id"])["discarded_by"] is None


# --- the draft_withdraw tool, each reply ---------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_withdraws_an_open_draft_and_keeps_the_file(mail):
    saved = await _draft(mail)
    out = await _withdraw(mail.thread, saved["draft_id"])
    assert out == (f"Withdrew draft {saved['draft_id']}. It is no longer in the person's list and won't be "
                   "sent; the file stays as a record.")
    row = _row(saved["draft_id"])
    assert (row["state"], row["discarded_by"]) == ("discarded", "agent")
    assert (mail.workspace / saved["path"]).is_file()
    assert mail.sends == []


@pytest.mark.asyncio
async def test_tool_second_withdraw_is_idempotent(mail):
    saved = await _draft(mail)
    await _withdraw(mail.thread, saved["draft_id"])
    before = _row(saved["draft_id"])
    assert await _withdraw(mail.thread, saved["draft_id"]) == f"Draft {saved['draft_id']} was already withdrawn."
    assert _row(saved["draft_id"]) == before


@pytest.mark.asyncio
async def test_tool_refuses_an_unknown_draft_and_another_conversation(mail):
    saved = await _draft(mail)
    assert await _withdraw(mail.thread, "no-such-draft") == NOT_FOUND
    assert await _withdraw("someone-elses-thread", saved["draft_id"]) == NOT_FOUND
    assert _row(saved["draft_id"])["state"] == "open"


@pytest.mark.asyncio
async def test_tool_refuses_a_draft_being_sent_or_unconfirmed(mail):
    saved = await _draft(mail)
    claim_for_send(_row(saved["draft_id"]), (mail.workspace / saved["path"]).read_bytes())
    assert await _withdraw(mail.thread, saved["draft_id"]) == SENDING
    assert _row(saved["draft_id"])["state"] == "sending"


@pytest.mark.asyncio
async def test_tool_refuses_a_sent_draft(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    from api.email_drafts import send_now

    saved = await _draft(mail)
    text = (mail.workspace / saved["path"]).read_text()
    assert await send_now(_artifact(saved), _shown(saved, text), _owner(mail.thread)) == {"state": "sent"}
    assert await _withdraw(mail.thread, saved["draft_id"]) == SENT
    assert _row(saved["draft_id"])["state"] == "sent"


@pytest.mark.asyncio
async def test_tool_refuses_a_draft_the_person_declined(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    saved = await _draft(mail)
    await dont_send(_artifact(saved), _owner(mail.thread))
    assert await _withdraw(mail.thread, saved["draft_id"]) == PERSON
    assert _row(saved["draft_id"])["discarded_by"] == "person"


@pytest.mark.asyncio
async def test_tool_needs_a_draft_id(mail):
    assert (await _withdraw(mail.thread, "")).startswith("Error:")


def test_tool_schema_takes_only_draft_id():
    tool = DraftWithdrawTool()
    assert tool.name == "draft_withdraw" and tool.self_describing_errors
    assert tool.parameters == {
        "type": "object", "additionalProperties": False,
        "properties": {"draft_id": {"type": "string", "description": "The draft_id the draft tool returned."}},
        "required": ["draft_id"],
    }


def test_the_email_draft_tool_points_at_withdraw_and_nothing_else_changed():
    from tools.google_email import AFTER_DRAFT, EmailDraftTool

    description = EmailDraftTool().description
    assert description.endswith(f"{AFTER_DRAFT} To take back a draft you no longer want sent, "
                                "call draft_withdraw with its draft_id.")


# --- Activity ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_withdrawn_draft_leaves_the_persons_activity(mail):
    saved = await _draft(mail)
    _artifact(saved)
    owner = _owner(mail.thread)["id"]
    db = get_db()
    try:
        assert [row["external_id"] for row in draft_rows(db, owner)] == [saved["draft_id"]]
        await _withdraw(mail.thread, saved["draft_id"])
        assert draft_rows(db, owner) == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_withdraw_clears_the_review_ask_without_a_verdict(mail, monkeypatch):
    drive = AsyncMock()
    monkeypatch.setattr("plans.public.drive_threads", drive)
    saved = await _draft(mail)
    artifact = _artifact(saved)
    await asyncio.to_thread(_review_ask, mail.thread, artifact)
    assert len(_open_asks(artifact)) == 1
    owner = _owner(mail.thread)["id"]
    out = await _withdraw(mail.thread, saved["draft_id"])
    assert out.startswith("Withdrew draft")
    assert _open_asks(artifact) == []
    # A cleared ask must not leave a review row for the document behind the withdrawn draft.
    db = get_db()
    try:
        assert draft_rows(db, owner) == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_withdraw_with_no_review_ask_is_fine(mail):
    saved = await _draft(mail)
    _artifact(saved)
    assert (await _withdraw(mail.thread, saved["draft_id"])).startswith("Withdrew draft")


@pytest.mark.asyncio
async def test_withdraw_of_an_unregistered_file_is_fine(mail):
    saved = await _draft(mail)
    assert (await _withdraw(mail.thread, saved["draft_id"])).startswith("Withdrew draft")
    assert _row(saved["draft_id"])["state"] == "discarded"


WITHDREW = "Withdrew draft {id}. It is no longer in the person's list and won't be sent; the file stays as a record."
NOT_CLEARED = (" Its review request couldn't be cleared, so it may still show in the person's list as a review; "
               "settle it yourself.")


def _lookup_raises(monkeypatch):
    def boom(_path):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr("registry.service.find_file_identity", boom)


def _supersede_refused(monkeypatch):
    from doceditor.review_bar import AnswerRefused

    def refuse(*_args, **_kwargs):
        raise AnswerRefused("ask_closed", "the ask cannot be settled")

    monkeypatch.setattr("registry.attention.clear_attention", refuse)


def _clear_raises(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("attention store unavailable")

    monkeypatch.setattr("registry.attention.clear_attention", boom)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_lookup_raises, _supersede_refused, _clear_raises],
                         ids=["lookup_raises", "supersede_refused", "clear_attention_raises"])
async def test_withdraw_says_when_the_review_request_could_not_be_cleared(mail, monkeypatch, fail):
    monkeypatch.setattr("plans.public.drive_threads", AsyncMock())
    saved = await _draft(mail)
    artifact = _artifact(saved)
    await asyncio.to_thread(_review_ask, mail.thread, artifact)
    fail(monkeypatch)
    out = await _withdraw(mail.thread, saved["draft_id"])
    assert out == WITHDREW.format(id=saved["draft_id"]) + NOT_CLEARED
    # The withdrawal itself stands: only the review request was left over, and the reply says so.
    row = _row(saved["draft_id"])
    assert (row["state"], row["discarded_by"]) == ("discarded", "agent")


@pytest.mark.asyncio
async def test_withdraw_stays_quiet_when_the_ask_was_already_gone(mail, monkeypatch):
    from doceditor.review_bar import AnswerRefused

    def stale(*_args, **_kwargs):
        raise AnswerRefused("ask_stale", "no open ask")

    monkeypatch.setattr("registry.attention.clear_attention", stale)
    saved = await _draft(mail)
    _artifact(saved)
    assert await _withdraw(mail.thread, saved["draft_id"]) == WITHDREW.format(id=saved["draft_id"])


@pytest.mark.asyncio
async def test_dont_send_and_withdraw_settle_the_review_through_one_helper(mail, monkeypatch):
    """Both closings go through ``settle_review``; a failure in it reaches each caller's own words."""
    monkeypatch.setattr("plans.public.drive_threads", AsyncMock())
    notice = AsyncMock(return_value=True)
    monkeypatch.setattr("events.delivery.deliver_to_thread", notice)
    calls: list[dict] = []

    def failing(artifact_id, woken, *, source, **outcome):
        calls.append({"source": source, **outcome})
        return False

    monkeypatch.setattr("tools.reviewed_drafts.settle_review", failing)
    withdrawn = await _draft(mail)
    _artifact(withdrawn)
    assert (await _withdraw(mail.thread, withdrawn["draft_id"])).endswith(NOT_CLEARED)
    declined = await _draft(mail, subject="Dinner")
    assert await dont_send(_artifact(declined), _owner(mail.thread)) == {"state": "discarded"}
    assert "Its review request couldn't be marked answered; settle it yourself." in notice.await_args.args[2]
    assert [(call["source"], call["outcome"]) for call in calls] == [
        ("draft-withdraw", "supersede"), ("draft-send", "answer")]


@pytest.mark.asyncio
async def test_withdraw_wakes_through_the_same_drive_as_the_persons_answer(mail, monkeypatch):
    drive = AsyncMock()
    monkeypatch.setattr("plans.public.drive_threads", drive)
    saved = await _draft(mail)
    artifact = _artifact(saved)
    await asyncio.to_thread(_review_ask, mail.thread, artifact)
    await _withdraw(mail.thread, saved["draft_id"])
    for call in drive.await_args_list:
        assert isinstance(call.args[0], list)


# --- the lock the person's Send now holds -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("settles,expected,state", [("sending", SENDING, "sending"), ("sent", SENT, "sent")])
async def test_a_withdraw_waits_for_send_now_then_refuses(mail, settles, expected, state):
    saved = await _draft(mail)
    draft_id = saved["draft_id"]
    async with draft_lock(draft_id):
        task = asyncio.ensure_future(_withdraw(mail.thread, draft_id))
        await asyncio.sleep(0.2)
        assert not task.done(), "withdraw must wait while Send now holds the draft's lock"
        assert _row(draft_id)["state"] == "open"
        claim_for_send(_row(draft_id), (mail.workspace / saved["path"]).read_bytes())
        if settles == "sent":
            mark_sent(draft_id, "ext-1")
    assert await asyncio.wait_for(task, 5) == expected
    row = _row(draft_id)
    assert (row["state"], row["discarded_by"]) == (state, None)


# --- artifact_update hidden=true ---------------------------------------------------------------------

NOTICE = ("That document is an open draft, so its Send ask stays in the person's list. "
          "To take it back, call draft_withdraw with draft_id {id}.")


async def _hide(mail, artifact_id: str) -> dict:
    from tools.artifacts import ArtifactUpdateTool

    out = await ArtifactUpdateTool().execute(artifact_id=artifact_id, hidden=True, _thread_id=mail.thread)
    assert not out.startswith("Error"), out
    return json.loads(out)


@pytest.mark.asyncio
async def test_hiding_an_open_drafts_document_says_to_use_withdraw(mail):
    saved = await _draft(mail)
    reply = await _hide(mail, _artifact(saved))
    assert reply["artifact"]["surfacing"] == "quiet"
    assert reply["notice"] == NOTICE.format(id=saved["draft_id"])
    # The hide is not a refusal and is not a withdrawal: the draft is still open.
    assert _row(saved["draft_id"])["state"] == "open"


@pytest.mark.asyncio
async def test_hiding_a_settled_drafts_document_adds_no_line(mail, monkeypatch):
    saved = await _draft(mail)
    artifact = _artifact(saved)
    await _withdraw(mail.thread, saved["draft_id"])
    reply = await _hide(mail, artifact)
    assert set(reply) == {"artifact"}


@pytest.mark.asyncio
async def test_hiding_a_document_that_is_not_a_draft_is_unchanged(mail):
    from registry.service import register_write
    from tools.reviewed_drafts import working_root

    folder = working_root(mail.thread)
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / "notes.md"
    note.write_text("not a draft\n")
    registered = register_write(mail.thread, str(note.resolve()), notify=False)
    assert registered is not None
    reply = await _hide(mail, registered["id"])
    assert set(reply) == {"artifact"} and reply["artifact"]["surfacing"] == "quiet"


@pytest.mark.asyncio
async def test_showing_a_drafts_document_adds_no_line(mail):
    from tools.artifacts import ArtifactUpdateTool

    saved = await _draft(mail)
    artifact = _artifact(saved)
    out = json.loads(await ArtifactUpdateTool().execute(artifact_id=artifact, hidden=False, _thread_id=mail.thread))
    assert set(out) == {"artifact"}



OTHER_NOTICE = ("That document is an open email draft another conversation saved, so its Send ask stays in the "
                "person's list; only that conversation can take it back.")


@pytest.mark.asyncio
async def test_hiding_another_conversations_open_draft_does_not_offer_withdraw(mail):
    from tests.registry_helpers import make_thread
    from tools.artifacts import ArtifactUpdateTool

    saved = await _draft(mail)
    artifact = _artifact(saved)
    other = make_thread(get_db(), prefix="other")
    # Hiding acts on one pane: another conversation tidying the saving conversation's pane names it.
    out = await ArtifactUpdateTool().execute(artifact_id=artifact, hidden=True, thread_id=mail.thread,
                                             _thread_id=other)
    assert not out.startswith("Error"), out
    reply = json.loads(out)
    assert reply["notice"] == OTHER_NOTICE
    assert "draft_withdraw" not in reply["notice"]
    assert _row(saved["draft_id"])["state"] == "open"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["invite", "message"])
async def test_hiding_an_open_invite_or_message_draft_adds_no_line(mail, kind):
    """Activity lists a Send row for an email draft only, so hiding another kind's document promises nothing."""
    from registry.service import register_write
    from tools.reviewed_drafts import save_draft

    saved = await save_draft(
        thread_id=mail.thread, kind=kind, extension=".md", prefix=f"{kind}-drafts", account_id="acct",
        target={"account_id": "acct"}, text=f"A {kind} draft\n", draft_id=None,
        context={"_thread_id": mail.thread}, description=f"A {kind} draft the person reviews.",
    )
    assert _row(saved["draft_id"])["kind"] == kind
    path = _row(saved["draft_id"])["path"]
    registered = register_write(mail.thread, str((mail.workspace / path).resolve()), notify=False)
    assert registered is not None
    reply = await _hide(mail, registered["id"])
    assert set(reply) == {"artifact"}
    assert _row(saved["draft_id"])["state"] == "open"
