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
        claim_for_send(draft_id)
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
    claim_for_send(saved["draft_id"])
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
    claim_for_send(saved["draft_id"])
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
        claim_for_send(draft_id)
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
