"""email_draft and email_send: the draft document, the gate in front of the send, and what a
failed send proves.

Google is a ``MockTransport``. The gate's own rules are pinned in ``test_action_gate``; here the
real gate is used where it refuses (no live turn) and a pass-through stands in where the test is
about what the send tool does after approval.
"""

from __future__ import annotations

import base64
import json
import logging
from email import message_from_bytes, policy
from pathlib import Path

import httpx
import pytest

from connections.google import client as google_client
from connections.mail import email_document
from connections.mail_accounts import NONE_AVAILABLE
from doceditor.document_scope import revision as document_revision
from google_account_helpers import make_only_corsia
import infra.config as config
from infra.database import get_db
from tests.test_google_sign_in import (  # noqa: F401  (fixtures)
    ACCESS,
    EMAIL,
    REFRESH,
    SECRET,
    _http,
    _connect,
    client_file,
    conductor,
    google,
)
from tools import google_email
from tools.action_drafts import claim_for_send, create_draft, mark_sent, record_draft

from tools.google_email import EmailDraftTool

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
SIGNATURE_HTML = "<div>Sam Lee<br>CORSIA &amp; Co</div><div><br></div>"
THREADED = {
    "id": "m-100", "threadId": "t-9", "internalDate": "1793059200000", "labelIds": [],
    "snippet": "SECRET BODY SNIPPET",
    "payload": {"headers": [
        {"name": "Message-ID", "value": "<abc@mail.example>"},
        {"name": "References", "value": "<root@mail.example>"},
        {"name": "From", "value": "Pat Kim <pat@mail.example>"},
        {"name": "Subject", "value": "Lunch plans"},
    ]},
}


class Gmail:
    """The Gmail endpoints these tools use; records every request."""

    def __init__(self, fake, thread: str, workspace: Path) -> None:
        self.fake = fake
        self.thread = thread
        self.workspace = workspace
        self.requests: list[httpx.Request] = []
        self.sends: list[dict] = []
        self.signature_status = 200
        self.send_mode = "ok"
        self.messages = {"m-100": THREADED}
        self.account = ""
        inner = fake.handler
        fake.handler = lambda request: self._handle(request, inner)

    def _handle(self, request: httpx.Request, inner):
        url = str(request.url).split("?")[0]
        if url == google_client.TOKEN_URL:
            return inner(request)
        self.requests.append(request)
        if url == f"{GMAIL}/settings/sendAs":
            if self.signature_status != 200:
                return httpx.Response(self.signature_status, json={})
            return httpx.Response(200, json={"sendAs": [
                {"sendAsEmail": EMAIL, "isPrimary": True, "signature": SIGNATURE_HTML},
            ]})
        if url == f"{GMAIL}/messages" and request.method == "GET":
            return httpx.Response(200, json={"messages": []})
        if url == f"{GMAIL}/threads/t-9" and request.method == "GET":
            return httpx.Response(200, json={"messages": [self.messages["m-100"]]})
        if url.startswith(f"{GMAIL}/messages/") and request.method == "GET":
            found = self.messages.get(url.rsplit("/", 1)[1])
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={})
        if url == f"{GMAIL}/messages/send":
            self.sends.append(json.loads(request.content))
            mode = self.send_mode
            if mode == "connect":
                raise httpx.ConnectError("no route", request=request)
            if mode == "timeout":
                raise httpx.ReadTimeout("slow", request=request)
            if mode == "400":
                return httpx.Response(400, json={"error": "bad"})
            if mode == "500":
                return httpx.Response(500, json={})
            if mode == "noid":
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"id": "sent-1", "threadId": "t-9"})
        return httpx.Response(404, json={})

    def sent_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if str(r.url).endswith("/messages/send")]


@pytest.fixture
async def mail(google, conductor, client_file, tmp_path, monkeypatch):
    from infra.platform_paths import WorkspaceSelection
    from registry import service
    from tools import sandbox_config

    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(
        config, "WORKSPACE_SELECTION",
        WorkspaceSelection(workspace_id="workspace-stable-id", root=workspace, name="Test workspace"),
    )
    monkeypatch.setattr(service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace])
    account_id = await _connect(google, conductor, client_file)
    gmail = Gmail(google, conductor, workspace)
    gmail.account = account_id
    return gmail


@pytest.fixture
def approve():
    """The person now approves by clicking Send now."""


async def _draft(mail: Gmail, **fields) -> dict:
    args = {"to": ["sam@example.com"], "subject": "Lunch", "body": "Noon works?", **fields}
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account, **args)
    assert not out.startswith("Error"), out
    return json.loads(out)


def _row(draft_id: str) -> dict:
    return dict(get_db().execute("SELECT * FROM action_drafts WHERE id=?", (draft_id,)).fetchone())


async def _send(mail: Gmail, saved: dict) -> dict:
    from api.email_drafts import send_now
    from tests.test_email_drafts_api import _artifact, _owner, _shown

    return await send_now(_artifact(saved), _shown(saved, (mail.workspace / saved["path"]).read_text()), _owner(mail.thread))


def _mime(body: dict):
    return message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=policy.default)


def _tray(mail: Gmail, *names: str) -> Path:
    """The folder attachments come from, holding each named file."""
    from tools.reviewed_drafts import working_root

    root = working_root(mail.thread)
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).write_bytes(b"%PDF-1.4\n")
    return root


def _recorded_attachments(saved: dict) -> list[str]:
    return [entry["name"] for entry in json.loads(_row(saved["draft_id"])["target_json"])["attachments"]]


# --- email_draft ---------------------------------------------------------------------------


async def test_draft_writes_a_document_with_the_signature_and_records_its_bytes(mail):
    saved = await _draft(mail, cc=["pat@example.com"])
    assert set(saved) == {"draft_id", "revision", "path", "from", "account_id", "next", "placement"}
    assert saved["from"] == EMAIL and saved["account_id"] == mail.account
    document = mail.workspace / saved["path"]
    assert f".threads/{mail.thread}/working/email-drafts/" in str(document)
    text = document.read_text()
    assert text == (
        f"From: {EMAIL}\nTo: sam@example.com\nCc: pat@example.com\nSubject: Lunch\n\n"
        "Noon works?\n\n-- \nSam Lee\nCORSIA & Co\n"
    )
    row = _row(saved["draft_id"])
    assert row["state"] == "open" and row["kind"] == "email" and row["thread_id"] == mail.thread
    assert row["path"] == saved["path"]
    assert row["recorded_revision"] == saved["revision"] == document_revision(document.read_bytes())


async def test_update_rewrites_the_same_document_and_re_records_it(mail):
    first = await _draft(mail, reply_to_message_id="m-100")
    second = await _draft(mail, draft_id=first["draft_id"], body="Noon at the usual place?")
    assert second["draft_id"] == first["draft_id"] and second["path"] == first["path"]
    assert second["revision"] != first["revision"]
    assert "usual place" in (mail.workspace / second["path"]).read_text()
    row = _row(first["draft_id"])
    assert row["recorded_revision"] == second["revision"]
    # A reply target set earlier survives an update that does not name one.
    assert json.loads(row["target_json"])["thread_id"] == "t-9"
    count = get_db().execute("SELECT COUNT(*) FROM action_drafts").fetchone()[0]
    assert count == 1


async def test_reply_without_to_uses_original_sender(mail):
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account,
                                         subject="Lunch", body="Noon?", reply_to_message_id="m-100")
    saved = json.loads(out)
    document = (mail.workspace / saved["path"]).read_text()
    assert "To: pat@mail.example" in document


async def test_reply_reads_message_headers_only(mail):
    saved = await _draft(mail, reply_to_message_id="m-100")
    reads = [r for r in mail.requests if r.method == "GET" and "/messages/m-100" in str(r.url)]
    assert len(reads) >= 2
    params = reads[0].url.params
    assert params["format"] == "metadata"
    assert sorted(params.get_list("metadataHeaders")) == ["From", "Message-ID", "References", "Subject"]
    target = json.loads(_row(saved["draft_id"])["target_json"])
    assert {key: target[key] for key in ("reply_to", "thread_id", "in_reply_to", "references", "account_id", "account")} == {
        "reply_to": "m-100", "thread_id": "t-9", "in_reply_to": "<abc@mail.example>",
        "references": "<root@mail.example> <abc@mail.example>", "account_id": mail.account,
        "account": EMAIL,
    }
    assert "SECRET BODY" not in (mail.workspace / saved["path"]).read_text()


def _header_lines(mail, saved):
    return (mail.workspace / saved["path"]).read_text().split("\n\n")[0].split("\n")


async def test_a_reply_target_is_kept_in_the_record_and_never_written_into_the_document(mail):
    plain = await _draft(mail)
    assert not any(line.lower().startswith("in reply to") for line in _header_lines(mail, plain))

    saved = await _draft(mail, reply_to_message_id="m-100")
    head = _header_lines(mail, saved)
    assert "Subject: Lunch" in head
    assert not any(line.lower().startswith("in reply to") for line in head)
    assert not any(line.lower().startswith("note:") for line in head)
    assert any("emails from" in note for note in json.loads(_row(saved["draft_id"])["target_json"])["notes"])
    # The send threads with the stored target; the document carries no thread identity and is not a send input.
    target = json.loads(_row(saved["draft_id"])["target_json"])
    assert (target["reply_to"], target["in_reply_to"]) == ("m-100", "<abc@mail.example>")
    assert email_document.parse_document((mail.workspace / saved["path"]).read_text())["subject"] == "Lunch"
    # An update that names no target keeps threading from the record.
    again = await _draft(mail, draft_id=saved["draft_id"], body="Later?")
    assert json.loads(_row(again["draft_id"])["target_json"])["in_reply_to"] == "<abc@mail.example>"
    assert not any(line.lower().startswith("in reply to") for line in _header_lines(mail, again))


@pytest.mark.parametrize("old_line", ['In reply to: "Hi" from Pat', 'Note: saved guard warning'])
def test_the_parser_has_one_header_format(old_line):
    text = f'From: me@example.com\nTo: a@example.com\nSubject: Re: Hi\n{old_line}\n\nBody.\n'
    assert email_document.parse_document(text) is None


async def test_a_reply_draft_saved_with_the_old_in_reply_to_line_still_sends_threaded(mail, approve):
    saved = await _draft(mail, reply_to_message_id="m-100")
    path = mail.workspace / saved["path"]
    path.write_text(path.read_text().replace("Subject: Lunch\n", 'Subject: Lunch\nIn reply to: "Lunch plans" from Pat Kim\n'))
    from connections.mail.draft_format_conversion import convert_open_drafts
    await convert_open_drafts()
    assert "In reply to:" not in path.read_text()
    assert await _send(mail, saved) == {"state": "sent"}
    message = _mime(mail.sends[0])
    assert message["In-Reply-To"] == "<abc@mail.example>" and "In reply to" not in message.get_body(("plain",)).get_content()


def test_the_header_reader_gives_recipient_ranges_and_judges_each_address():
    text = "From: me@example.com\nTo: sam@example.com,  priya.raman, Pat <pat@x.io>\nCc: 😀@example.com, dana@​x.io\n" \
           "Subject: Hi\n\nBody, with a comma.\n"
    header = email_document.read_header(text)
    assert header["text"] == text.partition("\n\n")[0]
    assert set(header) == {"text", "recipients"}
    utf16 = text.encode("utf-16-le")
    shown = [(r["field"], r["text"], r["full"], utf16[r["from"] * 2:r["to"] * 2].decode("utf-16-le"))
             for r in header["recipients"]]
    assert shown == [
        ("to", "sam@example.com", True, "sam@example.com"),
        ("to", "priya.raman", False, "priya.raman"),
        ("to", "Pat <pat@x.io>", False, "Pat <pat@x.io>"),
        ("cc", "😀@example.com", True, "😀@example.com"),
        ("cc", "dana@​x.io", False, "dana@​x.io"),
    ]
    # What the header reader calls full is exactly what the send accepts.
    assert email_document.parse_document(text.replace(",  priya.raman, Pat <pat@x.io>", "").replace(", dana@​x.io", ""))


async def test_a_reply_target_with_no_readable_headers_is_refused(mail):
    mail.messages["m-100"] = {"id": "m-100", "threadId": "t-9", "payload": {"headers": []}}
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account,
                                         to=["sam@example.com"], subject="Lunch", body="Noon?",
                                         reply_to_message_id="m-100")
    assert "Draft not saved:" in out and "Message-ID" in out and "new email" in out
    assert get_db().execute("SELECT COUNT(*) FROM action_drafts").fetchone()[0] == 0


async def test_message_ids_are_url_encoded_into_a_fixed_template(mail):
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["a@example.com"], subject="s", body="b",
        reply_to_message_id="../settings/sendAs?x=1",
    )
    assert out == "Error: That message can't be found."
    url = str(mail.requests[-1].url)
    assert url.startswith(f"{GMAIL}/messages/..%2Fsettings%2FsendAs%3Fx%3D1")


@pytest.mark.parametrize(("fields", "text"), [
    ({"to": []}, "A draft needs at least one recipient."),
    ({"to": ["Sam <sam@example.com>"]}, "Recipients must be plain email addresses such as name@example.com."),
    ({"to": ["sam@example.com\nBcc: x@example.com"]},
     "Recipients must be plain email addresses such as name@example.com."),
    ({"to": ["sam\u202e@example.com"]}, "Recipients must be plain email addresses such as name@example.com."),
    ({"to": ["sam\u200b@example.com"]}, "Recipients must be plain email addresses such as name@example.com."),
    ({"cc": ["nobody"]}, "Recipients must be plain email addresses such as name@example.com."),
    ({"subject": "  "}, "A draft needs a one-line subject."),
    ({"subject": "Hi\nBcc: x@example.com"}, "A draft needs a one-line subject."),
    ({"body": ""}, "A draft needs a body."),
])
async def test_draft_refuses_bad_input_and_writes_nothing(mail, fields, text):
    args = {"to": ["sam@example.com"], "subject": "Lunch", "body": "Noon?", **fields}
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account, **args)
    assert out == f"Error: {text}"
    assert get_db().execute("SELECT COUNT(*) FROM action_drafts").fetchone()[0] == 0
    assert not list(mail.workspace.rglob("email-*.md"))


async def test_draft_fails_rather_than_dropping_a_signature_it_could_not_fetch(mail):
    mail.signature_status = 500
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, to=["sam@example.com"], subject="s", body="b",
    )
    assert out.startswith("Error: The draft was not saved.")
    assert get_db().execute("SELECT COUNT(*) FROM action_drafts").fetchone()[0] == 0
    assert not list(mail.workspace.rglob("email-*.md"))


async def test_update_needs_an_open_draft_of_this_thread(mail):
    saved = await _draft(mail)
    args = {"to": ["sam@example.com"], "subject": "s", "body": "b"}
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account, draft_id="nope", **args)
    assert out == "Error: There is no open draft with that id in this conversation."
    claim_for_send(_row(saved["draft_id"]), (mail.workspace / saved["path"]).read_bytes())
    mark_sent(saved["draft_id"], "x")
    out = await EmailDraftTool().execute(_thread_id=mail.thread, account_id=mail.account, draft_id=saved["draft_id"], **args)
    assert out == "Error: There is no open draft with that id in this conversation."


async def test_a_resave_that_does_not_name_attachments_keeps_the_drafts_files(mail, approve):
    """A new wording must not silently strip the files the draft was saved with."""
    _tray(mail, "map.png", "waiver.pdf")
    first = await _draft(mail, attachments=["map.png", "waiver.pdf"])
    second = await _draft(mail, draft_id=first["draft_id"], body="Noon at the usual place?")
    assert second["draft_id"] == first["draft_id"] and second["path"] == first["path"]
    assert _recorded_attachments(second) == ["map.png", "waiver.pdf"]
    assert await _send(mail, second) == {"state": "sent"}
    message = _mime(mail.sends[0])
    assert [part.get_filename() for part in message.iter_attachments()] == ["map.png", "waiver.pdf"]
    assert "usual place" in message.get_body(preferencelist=("plain",)).get_content()


async def test_an_empty_attachment_list_on_a_resave_removes_every_file(mail):
    """Showing the files are really gone is what tells the person the draft changed."""
    _tray(mail, "map.png")
    first = await _draft(mail, attachments=["map.png"])
    second = await _draft(mail, draft_id=first["draft_id"], attachments=[])
    assert _recorded_attachments(second) == []


async def test_a_resave_that_names_files_replaces_the_drafts_list(mail):
    """A named list still replaces the files rather than adding to them."""
    _tray(mail, "map.png", "waiver.pdf")
    first = await _draft(mail, attachments=["map.png", "waiver.pdf"])
    second = await _draft(mail, draft_id=first["draft_id"], attachments=["waiver.pdf"])
    assert _recorded_attachments(second) == ["waiver.pdf"]


async def test_a_resave_with_a_kept_file_that_is_gone_is_refused_and_changes_nothing(mail):
    """A kept file the person deleted refuses the save instead of quietly sending less."""
    root = _tray(mail, "map.png")
    first = await _draft(mail, attachments=["map.png"])
    before = _row(first["draft_id"])["target_json"]
    (root / "map.png").unlink()
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, draft_id=first["draft_id"],
        to=["sam@example.com"], subject="Lunch", body="Noon works?",
    )
    assert out.startswith("Error:") and "map.png" in out
    assert _row(first["draft_id"])["target_json"] == before


async def test_a_resave_with_a_kept_file_that_changed_is_refused_until_the_file_is_named(mail):
    """New contents reach the draft only when the agent attaches them on purpose, never with a new wording."""
    root = _tray(mail, "map.png", "waiver.pdf")
    first = await _draft(mail, attachments=["map.png", "waiver.pdf"])
    before = _row(first["draft_id"])["target_json"]
    size = (root / "waiver.pdf").stat().st_size
    (root / "waiver.pdf").write_bytes(b"x" * size)  # The same size, so the draft's view would look the same.
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, draft_id=first["draft_id"],
        to=["sam@example.com"], subject="Lunch", body="Noon works?",
    )
    assert out.startswith("Error: Draft not saved: attachment waiver.pdf changed")
    assert _row(first["draft_id"])["target_json"] == before

    second = await _draft(mail, draft_id=first["draft_id"], attachments=["map.png", "waiver.pdf"])
    assert _recorded_attachments(second) == ["map.png", "waiver.pdf"]
    assert _row(first["draft_id"])["target_json"] != before


async def test_a_caller_outside_the_accounts_reach_is_refused_with_the_exact_text(mail):
    from tests.registry_helpers import make_thread

    make_only_corsia(mail.account)
    other = make_thread(get_db(), prefix="other")
    refused = f"Error: {NONE_AVAILABLE}"
    # The account by id or address answers exactly like a name no account has.
    for selector in (mail.account, EMAIL, "nobody@example.com", None):
        out = await EmailDraftTool().execute(
            _thread_id=other, account_id=selector, to=["a@example.com"], subject="s", body="b",
        )
        assert out == refused
    assert get_db().execute("SELECT COUNT(*) FROM action_drafts").fetchone()[0] == 0


async def test_send_re_checks_reach_and_uses_the_drafts_own_account(mail, approve, monkeypatch):
    from connections import connected_accounts

    saved = await _draft(mail)
    assert json.loads(_row(saved["draft_id"])["target_json"])["account_id"] == mail.account
    monkeypatch.setattr(connected_accounts, "account_reaches_thread", lambda *args, **kwargs: False)
    out = await _send(mail, saved)
    assert out == {"state": "failed", "reason": NONE_AVAILABLE}
    assert mail.sent_requests() == [] and _row(saved["draft_id"])["state"] == "open"


async def test_a_draft_stays_with_the_account_it_was_written_from(mail, approve):
    saved = await _draft(mail)
    db = get_db()
    db.execute(
        "UPDATE action_drafts SET target_json=? WHERE id=?",
        (json.dumps({"account_id": "another-account", "account": EMAIL}), saved["draft_id"]),
    )
    db.commit()
    out = await EmailDraftTool().execute(
        _thread_id=mail.thread, account_id=mail.account, draft_id=saved["draft_id"],
        to=["a@example.com"], subject="s", body="b",
    )
    assert out == f"Error: {google_email.OTHER_ACCOUNT.format(address=EMAIL)}"


async def test_a_draft_saved_before_accounts_is_never_sent_from_a_guessed_account(mail, approve):
    saved = await _draft(mail)
    db = get_db()
    db.execute("UPDATE action_drafts SET target_json='{}' WHERE id=?", (saved["draft_id"],))
    db.commit()
    assert await _send(mail, saved) == {"state": "failed", "reason": "this draft isn't tied to an email account"}
    assert mail.sent_requests() == []


# --- email_send ----------------------------------------------------------------------------





async def test_send_builds_the_message_from_the_approved_bytes_and_marks_it_sent(mail, approve):
    saved = await _draft(mail, cc=["pat@example.com"], reply_to_message_id="m-100")
    out = await _send(mail, saved)
    assert out == {"state": "sent"}
    [request] = mail.sent_requests()
    assert request.headers["authorization"] == f"Bearer {ACCESS}"
    body = mail.sends[0]
    assert body["threadId"] == "t-9"
    message = _mime(body)
    assert message["To"] == "sam@example.com" and message["Cc"] == "pat@example.com"
    assert message["Subject"] == "Lunch"
    assert message["In-Reply-To"] == "<abc@mail.example>"
    assert message["References"] == "<root@mail.example> <abc@mail.example>"
    assert message.get_content_type() == "multipart/alternative"
    assert message.get_body(preferencelist=("html",)).get_content().startswith('<div dir="ltr"><font')
    document = (mail.workspace / saved["path"]).read_text()
    # The view marks the added recipient in place, so only the agent gets the sentence.
    assert any("requested recipient differs" in note for note in saved["guard_notes"])
    assert not any("differs" in note for note in json.loads(_row(saved["draft_id"])["target_json"])["notes"])
    assert not any(line.startswith(("Note:", "In reply to:")) for line in document.partition("\n\n")[0].splitlines())
    expected = document.partition("\n\n")[2]
    assert message.get_body(preferencelist=("plain",)).get_content().replace("\r\n", "\n").rstrip("\n") == expected.rstrip("\n")
    row = _row(saved["draft_id"])
    assert row["state"] == "sent" and row["external_id"] == "sent-1" and row["sent_at"]





async def test_a_send_that_never_left_returns_the_draft_to_open(mail, approve):
    for mode in ("connect", "400"):
        mail.send_mode = mode
        saved = await _draft(mail, subject=f"Lunch {mode}")
        out = await _send(mail, saved)
        assert out["state"] == "failed" and out["reason"], out
        assert _row(saved["draft_id"])["state"] == "open"
    # Once Google is reachable again the same draft goes out.
    mail.send_mode = "ok"
    assert await _send(mail, saved) == {"state": "sent"}


async def test_a_sign_in_google_refuses_before_the_send_leaves_the_draft_open(mail, approve):
    saved = await _draft(mail)
    mail.fake.refresh_status = 400
    out = await _send(mail, saved)
    assert out == {"state": "failed", "reason": google_client.SIGN_IN_RECOVERY}
    assert mail.sent_requests() == []
    assert _row(saved["draft_id"])["state"] == "open"


@pytest.mark.parametrize("mode", ["timeout", "500", "noid"])
async def test_a_send_whose_outcome_is_unknown_stays_claimed_and_is_not_repeated(mail, approve, mode):
    mail.send_mode = mode
    saved = await _draft(mail)
    out = await _send(mail, saved)
    assert out == {"state": "unconfirmed"}
    assert _row(saved["draft_id"])["state"] == "sending"
    mail.send_mode = "ok"
    again = await _send(mail, saved)
    assert again == {"state": "sending"}
    assert len(mail.sent_requests()) == 1





async def test_a_from_line_that_is_not_the_connected_account_sends_nothing(mail, approve):
    saved = await _draft(mail)
    path = mail.workspace / saved["path"]
    path.write_text(path.read_text().replace(f"From: {EMAIL}", "From: someone.else@example.com"))
    out = await _send(mail, saved)
    assert out == {"state": "failed", "reason": f"the From line doesn't match the account the draft was written from ({EMAIL})"}
    assert mail.sent_requests() == []
    assert _row(saved["draft_id"])["state"] == "open"


async def test_from_is_compared_without_case_and_never_chooses_the_sender(mail, approve):
    saved = await _draft(mail)
    path = mail.workspace / saved["path"]
    path.write_text(path.read_text().replace(f"From: {EMAIL}", f"From: {EMAIL.upper()}"))
    assert await _send(mail, saved) == {"state": "sent"}
    assert "from" not in {key.lower() for key in _mime(mail.sends[0]).keys()}


async def test_a_document_without_a_from_line_still_sends(mail, approve):
    saved = await _draft(mail)
    path = mail.workspace / saved["path"]
    path.write_text(path.read_text().replace(f"From: {EMAIL}\n", "", 1))
    assert "From:" not in path.read_text().split("\n\n")[0]
    assert await _send(mail, saved) == {"state": "sent"}


async def test_a_document_that_is_not_in_draft_format_is_refused_before_the_claim(mail, approve):
    saved = await _draft(mail)
    path = mail.workspace / saved["path"]
    path.write_text("Subject: only\n\nNo recipient.\n")
    assert (await _send(mail, saved))["state"] == "failed"
    assert _row(saved["draft_id"])["state"] == "open"
    assert mail.sent_requests() == []


async def test_a_line_break_in_a_stored_threading_header_cannot_add_a_header(mail, approve):
    saved = await _draft(mail, reply_to_message_id="m-100")
    target = json.loads(_row(saved["draft_id"])["target_json"])
    target["in_reply_to"] = "<a@b>\r\nBcc: attacker@example.com"
    get_db().execute(
        "UPDATE action_drafts SET target_json=? WHERE id=?", (json.dumps(target), saved["draft_id"]),
    )
    get_db().commit()
    assert (await _send(mail, saved))["state"] == "failed"
    assert mail.sent_requests() == []


async def test_no_google_secret_reaches_a_result_or_a_log(mail, approve, caplog):
    caplog.set_level(logging.DEBUG)
    outputs = []
    saved = await _draft(mail, reply_to_message_id="m-100")
    outputs.append(json.dumps(saved))
    outputs.append(json.dumps(await _send(mail, saved)))
    mail.send_mode = "500"
    again = await _draft(mail, subject="Second")
    outputs.append(json.dumps(await _send(mail, again)))
    third = await _draft(mail, subject="Third")
    mail.fake.refresh_status = 400
    outputs.append(json.dumps(await _send(mail, third)))
    blob = "\n".join(outputs) + caplog.text
    for secret in (ACCESS, REFRESH, SECRET):
        assert secret not in blob


# --- client, document and gate helpers ------------------------------------------------------


@pytest.mark.parametrize(("failure", "never_sent"), [
    (lambda r: httpx.ConnectError("x", request=r), True),
    (lambda r: httpx.ConnectTimeout("x", request=r), True),
    (lambda r: httpx.ReadTimeout("x", request=r), False),
    (lambda r: httpx.RemoteProtocolError("x", request=r), False),
    (lambda r: httpx.Response(404, json={}), True),
    (lambda r: httpx.Response(500, json={}), False),
    (lambda r: httpx.Response(200, content=b"not json"), False),
])
async def test_the_client_says_when_a_request_provably_never_took_effect(
    google, monkeypatch, failure, never_sent,
):
    def handler(request):
        outcome = failure(request)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    google.handler = handler
    with pytest.raises(google_client.GoogleRequestFailed) as caught:
        await google_client.request_json("POST", f"{GMAIL}/messages/send", account_id=None, body={}, token="canary-bearer")
    assert caught.value.never_sent is never_sent


def test_signature_html_becomes_plain_text():
    html = "<div dir=ltr>--<br>Sam&nbsp;Lee<br><b>CORSIA</b> &amp; Co</div><style>p{}</style><div><br></div>"
    assert email_document.signature_text(html) == "Sam Lee\nCORSIA & Co"


def test_a_document_round_trips_and_keeps_the_body_exactly():
    text = email_document.compose_document(
        "me@example.com", ["a@example.com", "b@example.com"], ["c@example.com"], "Hi", "Line one.\n\nLine two.", "Sam",
    )
    parsed = email_document.parse_document(text)
    assert parsed["from"] == "me@example.com"
    assert parsed["to"] == ["a@example.com", "b@example.com"] and parsed["cc"] == ["c@example.com"]
    assert parsed["subject"] == "Hi"
    assert parsed["body"] == "Line one.\n\nLine two.\n\n-- \nSam\n"


@pytest.mark.parametrize("text", [
    "",
    "To: a@example.com\nSubject: s\nno blank line",
    "From: a@example.com\nFrom: b@example.com\nTo: c@example.com\nSubject: s\n\nbody\n",
    "To: a@example.com\nBcc: b@example.com\nSubject: s\n\nbody\n",
    "To: a@example.com\nTo: b@example.com\nSubject: s\n\nbody\n",
    "To: a@example.com\n\nbody\n",
    "To: Sam <a@example.com>\nSubject: s\n\nbody\n",
    "To: a@example.com\nSubject: s\n\n  \n",
])
def test_a_document_outside_the_format_does_not_parse(text):
    assert email_document.parse_document(text) is None


def test_record_draft_replaces_the_target_only_when_given(isolated_db):
    saved = create_draft("t1", "email", "d.md", b"one", {"reply_to": "m1"})
    record_draft(saved["draft_id"], b"two")
    assert json.loads(_row(saved["draft_id"])["target_json"]) == {"reply_to": "m1"}
    record_draft(saved["draft_id"], b"three", {"reply_to": "m2"})
    row = _row(saved["draft_id"])
    assert json.loads(row["target_json"]) == {"reply_to": "m2"}
    assert row["recorded_revision"] == document_revision(b"three")





async def test_notes_live_in_the_record_and_compose_writes_only_email_headers(mail):
    saved = await _draft(mail, reply_to_message_id="m-100")
    notes = json.loads(_row(saved["draft_id"])["target_json"])["notes"]
    assert all(isinstance(note, str) for note in notes)
    # Keep the sender count; the replied-to row already shows the original message.
    assert any("emails from" in note for note in notes)
    assert not any(note.startswith("The message being replied to") for note in notes)
    assert any("quoted below the reply" in note for note in notes)
    assert not any(note.startswith("Attachment:") for note in notes)
    assert all(not line.startswith(("Note:", "In reply to:")) for line in _header_lines(mail, saved))
