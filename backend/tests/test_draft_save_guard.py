"""The draft save and send guard: an agent never saves over the person's edit, and a send
goes out only while the draft is still the version that was checked.

Every test drives the real tools, the real route and a real database; only the outside
service (Gmail's HTTP, the mail host's IMAP/SMTP, Messages' osascript) is replaced.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import infra.config as config
from api.email_drafts import send_now
from connections.mail.draft_format_conversion import convert_open_drafts
from delegation_fixtures import deleg_db  # noqa: F401 - fixture for the messages world
from doceditor.document_scope import revision as document_revision
from infra.database import get_db
from tests.test_action_gate import THREAD, workspace  # noqa: F401 - fixture
from tests.test_email_drafts_api import _artifact, _owner, _shown
from tests.test_google_email import _draft, _mime, _row, mail  # noqa: F401 - fixture
from tests.test_google_sign_in import client_file, conductor, google  # noqa: F401 - fixtures
from tests.test_messages_gate import env  # noqa: F401 - fixture
from tools import draft_reads
from tools.action_drafts import record_draft
from tools.action_gate import Approved, STALE_REVISION, check_action
from tools.calendar_list import CalendarDraftInviteTool
from tools.filesystem_rw import ReadFileTool
from tools.google_email import STILL_SENDING, EmailDraftTool, EmailSendTool
from tools.google_email import GATE as EMAIL_GATE
from tools.messages_draft_tools import MessagesDraftTool


def _refusal(path: str) -> str:
    """The one refusal a save over an unread change gets, exactly."""
    return (
        f"Not saved: this draft changed since you last read it, maybe by the person. "
        f"Read it with read_file ({path}), keep what they changed, then save again with this draft_id."
    )


def _changed_while_saving(path: str) -> str:
    """What a save of an open draft says when the draft changed under it, exactly."""
    return (
        f"The draft changed while it was being saved, so it is not recorded. "
        f"Read it with read_file ({path}), keep what changed, then save again with this draft_id."
    )


def _row_state(draft_id: str) -> dict:
    row = _row(draft_id)
    return {key: row[key] for key in ("state", "path", "target_json", "recorded_revision", "recorded_at")}


def _no_turn(thread: str) -> None:
    """A call with no person in the turn: a scheduled run, an event wake or another agent's ask."""
    from infra import state

    state._current_thread_id.set(thread)
    state._current_turn_identity.set(None)
    state._current_provider_call_id.set(None)
    state._current_tool_invocation_id.set(None)


INVITE = {
    "title": "Lunch", "start": "2026-12-26T17:00:00Z", "end": "2026-12-26T18:00:00Z",
    "attendees": ["sam@example.com"],
}


async def _read_now(path: Path, thread: str) -> str:
    return await ReadFileTool(workspace=config.WORKSPACE).execute(path=str(path), _thread_id=thread)


# --- 1. the save over an unread change is refused, for all three kinds ------------------------


async def test_1_email_an_agent_save_over_the_persons_edit_is_refused(mail):
    first = await _draft(mail)
    before = _row_state(first["draft_id"])
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="The agent's stale text.", draft_id=first["draft_id"])
    assert out == f"Error: {_refusal(first['path'])}"
    assert "stale text" not in path.read_text()
    assert "Changed by the person." in path.read_text()
    assert _row_state(first["draft_id"]) == before


async def test_1_invite_an_agent_save_over_the_persons_edit_is_refused(mail):
    out = await CalendarDraftInviteTool().execute(
        _thread_id=mail.thread, account_id=mail.account, description="Bring a sandwich.", **INVITE)
    first = json.loads(out)
    before = _row_state(first["draft_id"])
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Bring a sandwich.", "Bring a sandwich. Changed by the person."))
    again = await CalendarDraftInviteTool().execute(
        _thread_id=mail.thread, account_id=mail.account, description="Bring a sandwich.",
        draft_id=first["draft_id"], **INVITE)
    assert again == f"Error: {_refusal(first['path'])}"
    assert "Changed by the person." in path.read_text()
    assert _row_state(first["draft_id"]) == before


async def test_1_message_an_agent_save_over_the_persons_edit_is_refused(env, workspace):
    out = await MessagesDraftTool().execute(_thread_id=THREAD, chat_id="1", body="hello there")
    first = json.loads(out)
    before = _row_state(first["draft_id"])
    path = workspace / first["path"]
    path.write_text(path.read_text().replace("hello there", "hello there Changed by the person."))
    again = await MessagesDraftTool().execute(
        _thread_id=THREAD, chat_id="1", body="the agent's stale text", draft_id=first["draft_id"])
    assert again == f"Error: {_refusal(first['path'])}"
    assert "stale text" not in path.read_text()
    assert "Changed by the person." in path.read_text()
    assert _row_state(first["draft_id"]) == before


# --- 2. read, then save: it goes through, for all three kinds ----------------------------------


async def test_2_email_read_then_save_goes_through(mail):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    read = await _read_now(path, mail.thread)
    assert "Changed by the person." in read
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"], subject="Lunch",
        body="Changed by the person.\nThe agent keeps it and adds: works?", draft_id=first["draft_id"])
    assert not out.startswith("Error"), out
    assert "Changed by the person." in path.read_text()
    assert _row(first["draft_id"])["recorded_revision"] == document_revision(path.read_bytes())


async def test_2_invite_read_then_save_goes_through(mail):
    out = await CalendarDraftInviteTool().execute(
        _thread_id=mail.thread, account_id=mail.account, description="Bring a sandwich.", **INVITE)
    first = json.loads(out)
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Bring a sandwich.", "Bring a sandwich. Changed by the person."))
    read = await _read_now(path, mail.thread)
    assert "Changed by the person." in read
    again = await CalendarDraftInviteTool().execute(
        _thread_id=mail.thread, account_id=mail.account,
        description="Bring a sandwich. Changed by the person.", draft_id=first["draft_id"], **INVITE)
    assert not again.startswith("Error"), again
    assert "Changed by the person." in path.read_text()
    assert _row(first["draft_id"])["recorded_revision"] == document_revision(path.read_bytes())


async def test_2_message_read_then_save_goes_through(env, workspace):
    out = await MessagesDraftTool().execute(_thread_id=THREAD, chat_id="1", body="hello there")
    first = json.loads(out)
    path = workspace / first["path"]
    path.write_text(path.read_text().replace("hello there", "hello there Changed by the person."))
    read = await _read_now(path, THREAD)
    assert "Changed by the person." in read
    again = await MessagesDraftTool().execute(
        _thread_id=THREAD, chat_id="1", body="hello there Changed by the person.\nOne more line.",
        draft_id=first["draft_id"])
    assert not again.startswith("Error"), again
    assert "Changed by the person." in path.read_text()
    assert _row(first["draft_id"])["recorded_revision"] == document_revision(path.read_bytes())


# --- 3. the same, with the draft open in the live editor ---------------------------------------


async def _open_live(saved: dict, tmp_path, monkeypatch):
    """Open the draft's file as a live document, the way the editor does."""
    from doceditor import live_runtime
    from doceditor.live_runtime import LiveDocuments

    artifact_id = _artifact(saved)
    path = (config.WORKSPACE / saved["path"]).resolve()
    db = get_db()
    db_path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    db.close()
    manager = LiveDocuments(tmp_path / "live", workspace=config.WORKSPACE, db_path=db_path)
    monkeypatch.setattr(live_runtime, "_manager", manager)
    entry = await manager.open(artifact_id, path)
    return manager, entry


def _person_types(entry, text: str) -> None:
    """The person types into the open editor; the settled snapshot carries it at once."""
    from doceditor.live_store import BrowserMessage
    from doceditor.live_text import clone

    client = clone(entry.live.doc.get_update())
    vector = client.get_state()
    client["text"].insert(0, text)
    entry.live.receive(BrowserMessage("typing", client.get_update(vector)))


async def test_3_a_draft_open_in_the_live_editor_keeps_what_the_person_typed(mail, tmp_path, monkeypatch):
    first = await _draft(mail)
    manager, entry = await _open_live(first, tmp_path, monkeypatch)
    try:
        _person_types(entry, "Typed by the person. ")
        out = await EmailDraftTool().execute(
            _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
            subject="Lunch", body="The agent's stale text.", draft_id=first["draft_id"])
        assert out == f"Error: {_refusal(first['path'])}"
        assert "Typed by the person." in entry.live.text
        assert "stale text" not in entry.live.text
    finally:
        await manager.close()


async def test_3_typing_between_the_comparison_and_the_write_still_survives(mail, tmp_path, monkeypatch):
    """The person types after the guard's comparison and before the write lands: the live lane
    merges or refuses, and the person's words stay."""
    from tools import reviewed_drafts

    first = await _draft(mail)
    manager, entry = await _open_live(first, tmp_path, monkeypatch)
    try:
        path = (config.WORKSPACE / first["path"]).resolve()
        read = await _read_now(path, mail.thread)
        assert "Noon works?" in read
        real = reviewed_drafts.WriteFileTool

        class RacingWrite(real):
            async def execute(self, *args, **kwargs):
                _person_types(entry, "Raced by the person. ")
                return await real.execute(self, *args, **kwargs)

        monkeypatch.setattr(reviewed_drafts, "WriteFileTool", RacingWrite)
        out = await EmailDraftTool().execute(
            _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
            subject="Lunch", body="Noon works? Plus a line.", draft_id=first["draft_id"])
        assert out == f"Error: {_changed_while_saving(first['path'])}", out
        # The live lane merges or refuses the write; either way the person's words stay and
        # the merge is not recorded as the agent's save.
        text = entry.live.text
        assert "Raced by the person." in text
        assert _row(first["draft_id"])["recorded_revision"] == first["revision"]
    finally:
        await manager.close()


# --- 4 and 5. the person's Send, a failed send, then the agent's save --------------------------


async def test_4_after_a_failed_send_the_agent_cannot_save_its_old_text_over_the_persons(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    person = path.read_text().replace("Noon works?", "Noon works? Changed by the person.")
    path.write_text(person)
    mail.send_mode = "400"
    result = await send_now(_artifact(first), _shown(first, person), _owner(mail.thread))
    assert result["state"] == "failed"
    row = _row(first["draft_id"])
    assert row["state"] == "open"
    # The failed send put the agent's version back: only the agent's next save records a new one.
    assert row["recorded_revision"] == first["revision"]
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    assert out == f"Error: {_refusal(first['path'])}"
    assert "Changed by the person." in path.read_text()
    # As after a restart, with the in-memory reads emptied, the same refusal.
    draft_reads.clear_all()
    again = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    assert again == f"Error: {_refusal(first['path'])}"


async def test_5_after_a_failed_send_the_person_sends_their_version(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    person = path.read_text().replace("Noon works?", "Noon works? Changed by the person.")
    path.write_text(person)
    mail.send_mode = "400"
    assert (await send_now(_artifact(first), _shown(first, person), _owner(mail.thread)))["state"] == "failed"
    mail.send_mode = "ok"
    assert await send_now(_artifact(first), _shown(first, person), _owner(mail.thread)) == {"state": "sent"}
    assert "Changed by the person." in _mime(mail.sends[-1]).get_body(preferencelist=("plain",)).get_content()
    row = _row(first["draft_id"])
    assert row["state"] == "sent" and row["recorded_revision"] == document_revision(person.encode())


# --- 6 and 7. the read that happened before the next edit; the file that is gone ----------------


async def test_6_an_agent_that_read_before_the_person_edited_again_is_refused(mail):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    read = await _read_now(path, mail.thread)
    assert "Noon works?" in read
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    assert out == f"Error: {_refusal(first['path'])}"
    assert "Changed by the person." in path.read_text()


async def test_6_reading_some_of_a_draft_is_not_reading_it(mail):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    reader = ReadFileTool(workspace=config.WORKSPACE)

    async def save() -> str:
        return await EmailDraftTool().execute(
            _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
            subject="Lunch", body="Noon works?", draft_id=first["draft_id"])

    for part in ({"limit": 1}, {"offset": 3}):  # line 2 is never shown
        read = await reader.execute(path=str(path), _thread_id=mail.thread, **part)
        assert not read.startswith("Error"), read
        assert await save() == f"Error: {_refusal(first['path'])}"
    # The one line left makes it a read of the whole draft.
    await reader.execute(path=str(path), _thread_id=mail.thread, offset=2, limit=1)
    out = await save()
    assert not out.startswith("Error"), out


# Over what a model gets uncut, and over read_file's own cuts at 30,000 characters and at 2,000 lines.
@pytest.mark.parametrize("line,count", [("A line of the plan for the week ahead.", 350), ("A line of the plan for the week ahead.", 1100), ("x", 2100)])
async def test_6_a_long_draft_is_read_only_once_every_part_of_it_was_shown(mail, line, count):
    body = "\n".join([line] * count) + "\nNoon works?"

    async def save(**draft) -> str:
        return await EmailDraftTool().execute(
            _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"], subject="Lunch", body=body, **draft)

    first = json.loads(await save())
    path = mail.workspace / first["path"]
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    refused = (
        f"Error: Not saved: this draft changed since you last read it, maybe by the person. It is too long for one read: "
        f"read all of it with read_file ({first['path']}), using offset and limit, in parts small enough to come back uncut, "
        f"keep what they changed, then save again with this draft_id."
    )
    await _read_now(path, mail.thread)
    assert await save(draft_id=first["draft_id"]) == refused
    assert "Changed by the person." in path.read_text()

    reader, total, shown = ReadFileTool(workspace=config.WORKSPACE), len(path.read_text().splitlines()), ""
    for offset in range(1, total + 1, 200):
        assert await save(draft_id=first["draft_id"]) == refused
        shown += await reader.execute(path=str(path), _thread_id=mail.thread, offset=offset, limit=200)
    assert "Changed by the person." in shown
    out = await save(draft_id=first["draft_id"])
    assert not out.startswith("Error"), out


async def test_6_parts_of_two_versions_are_not_a_read_of_either(mail):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    reader = ReadFileTool(workspace=config.WORKSPACE)
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed once."))
    await reader.execute(path=str(path), _thread_id=mail.thread, limit=3)
    path.write_text(path.read_text().replace("Changed once.", "Changed twice."))
    await reader.execute(path=str(path), _thread_id=mail.thread, offset=4)
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    assert out == f"Error: {_refusal(first['path'])}"


@pytest.mark.parametrize("edited", [True, False])
async def test_6_converting_an_old_draft_never_counts_the_persons_edit_as_the_agents_save(mail, edited):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    path.write_bytes(path.read_bytes().replace(b"Subject:", b"In reply to: m-1\nSubject:", 1))
    record_draft(first["draft_id"], path.read_bytes())  # the agent's last save, in the old format
    if edited:
        path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    await convert_open_drafts()
    assert "In reply to:" not in path.read_text()
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    if edited:
        assert out == f"Error: {_refusal(first['path'])}"
        assert "Changed by the person." in path.read_text()
    else:
        assert not out.startswith("Error"), out


async def test_7_a_deleted_draft_file_is_written_back(mail):
    first = await _draft(mail)
    path = mail.workspace / first["path"]
    path.unlink()
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"],
        subject="Lunch", body="Noon works?", draft_id=first["draft_id"])
    assert not out.startswith("Error"), out
    assert "Noon works?" in path.read_text()
    assert _row(first["draft_id"])["recorded_revision"] == document_revision(path.read_bytes())


# --- 8 and 9. the send whose draft moved between its check and its claim -----------------------


async def test_8_a_send_continues_with_a_draft_saved_after_its_check(mail, monkeypatch):
    monkeypatch.setattr("events.delivery.deliver_to_thread", AsyncMock(return_value=True))
    from connections.mail.email_document import build_message, parse_document
    from connections.mail_accounts import resolve_for_thread
    from infra.db_async import run_in_db
    from tools.mail_backends import backend_for
    from tools.reviewed_drafts import draft_target

    _no_turn(mail.thread)

    async def continue_send(verdict: Approved) -> str:
        """What every sender does after its check: claim and send the checked bytes."""
        account = await run_in_db(resolve_for_thread, mail.account, mail.thread)
        backend = backend_for(account)
        target = draft_target(verdict.draft)
        message = build_message(parse_document(verdict.data.decode("utf-8")), target)
        return await backend.send_email(verdict, account, message, target, EMAIL_GATE)

    # (a) The check passes on A; the draft is then saved as B; the send continues with A.
    first = await _draft(mail)
    verdict = await check_action("email", first["draft_id"], first["revision"])
    assert isinstance(verdict, Approved)
    await _draft(mail, draft_id=first["draft_id"], subject="Lunch B", body="B text.")
    assert await continue_send(verdict) == f"Error: {STALE_REVISION}"
    assert mail.sends == [] and _row(first["draft_id"])["state"] == "open"
    # B goes out with the person's Send now.
    assert await send_now(
        _artifact(first), _shown(first, (mail.workspace / first["path"]).read_text()), _owner(mail.thread),
    ) == {"state": "sent"}
    assert "B text." in _mime(mail.sends[0]).get_body(preferencelist=("plain",)).get_content()

    # (b) A new draft: the same refusal, then B goes out with the agent's own send of it.
    third = await _draft(mail, subject="Lunch C", body="C text.")
    verdict = await check_action("email", third["draft_id"], third["revision"])
    assert isinstance(verdict, Approved)
    fourth = await _draft(mail, draft_id=third["draft_id"], subject="Lunch D", body="D text.")
    assert await continue_send(verdict) == f"Error: {STALE_REVISION}"
    out = await EmailSendTool().execute(
        _thread_id=mail.thread, draft_id=third["draft_id"], revision=fourth["revision"])
    assert json.loads(out)["sent_message_id"] == "sent-1"
    assert "D text." in _mime(mail.sends[-1]).get_body(preferencelist=("plain",)).get_content()


async def test_9_a_target_only_change_also_stops_the_checked_send(mail):
    from connections.mail.email_document import build_message, parse_document
    from connections.mail_accounts import resolve_for_thread
    from infra.db_async import run_in_db
    from tools.mail_backends import backend_for
    from tools.reviewed_drafts import draft_target

    _no_turn(mail.thread)
    first = await _draft(mail)
    verdict = await check_action("email", first["draft_id"], first["revision"])
    assert isinstance(verdict, Approved)
    tray = config.WORKSPACE / ".threads" / mail.thread / "working"
    tray.mkdir(parents=True, exist_ok=True)
    (tray / "menu.txt").write_text("The menu.")
    # The agent saves the same text with an attachment: only target_json changes.
    second = await _draft(mail, draft_id=first["draft_id"], subject="Lunch", body="Noon works?",
                          attachments=[str(tray / "menu.txt")])
    assert second["revision"] == first["revision"]
    account = await run_in_db(resolve_for_thread, mail.account, mail.thread)
    backend = backend_for(account)
    target = draft_target(verdict.draft)
    message = build_message(parse_document(verdict.data.decode("utf-8")), target)
    assert await backend.send_email(verdict, account, message, target, EMAIL_GATE) == f"Error: {STALE_REVISION}"
    assert mail.sends == [] and _row(first["draft_id"])["state"] == "open"
    # The draft with its attachment goes out with the agent's own send.
    out = await EmailSendTool().execute(
        _thread_id=mail.thread, draft_id=first["draft_id"], revision=second["revision"])
    assert json.loads(out)["sent_message_id"] == "sent-1"
    assert len(mail.sends) == 1


# --- 10. two sends of one version --------------------------------------------------------------


async def test_10_two_sends_of_one_version_send_once(mail):
    _no_turn(mail.thread)
    first = await _draft(mail)
    # Gmail answers the first send only once the second has been refused, so the two always overlap.
    asked, answer, inner = asyncio.Event(), asyncio.Event(), mail.fake.handler

    async def held(request):
        response = inner(request)
        if str(request.url).endswith("/messages/send") and not asked.is_set():
            asked.set()
            await answer.wait()
        return response

    mail.fake.handler = held

    async def send() -> str:
        return await EmailSendTool().execute(
            _thread_id=mail.thread, draft_id=first["draft_id"], revision=first["revision"])

    sending = asyncio.create_task(send())
    await asked.wait()
    refused = await send()
    answer.set()
    assert STILL_SENDING in refused
    assert json.loads(await sending)["sent_message_id"] == "sent-1"
    assert len(mail.sends) == 1
    assert _row(first["draft_id"])["state"] == "sent"