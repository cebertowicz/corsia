"""Drafts, sending and invitations on a mail host: the same reviewed-draft gate as Gmail, over IMAP APPEND and SMTP.

Servers are the local TLS fakes in ``mailhost_fakes``; email sends go through Send now.
"""

from __future__ import annotations

import json
import logging
from email import message_from_bytes, policy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from mailhost_fakes import HOST_REPLY_MARKER, FakeSmtp
from mailhost_helpers import (  # noqa: F401  (fixtures)
    ADDRESS, PASSWORD, add_account, authority, conductor, env, row, run_check, servers,
)

import infra.config as config
from connections.mailhost import check, read as mailhost_read, store
from connections.mailhost import endpoints as mailhost_endpoints
from connections.mailhost.endpoints import Server
from connections.mailhost.errors import SENDER_REFUSED, MailHostError
from events.connectors import mail_poller as poller
from infra.database import get_db
from infra.platform_paths import WorkspaceSelection
from tools import calendar_list as google_calendar
from api.email_drafts import send_now
from tests.test_email_drafts_api import _artifact, _owner, _shown
from tools.action_gate import Approved
from tools.calendar_list import CalendarDraftInviteTool, CalendarSendInviteTool
from tools.google_email import EmailDraftTool

pytestmark = pytest.mark.asyncio


@pytest.fixture
def make_host(conductor, servers, tmp_path, monkeypatch):
    """Build a connected mail-host account on fake servers; ``imap`` / ``caldav`` tune what they answer."""
    from registry import service
    from tools import sandbox_config

    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(config, "WORKSPACE_SELECTION",
                        WorkspaceSelection(workspace_id="workspace-stable-id", root=workspace, name="Test workspace"))
    monkeypatch.setattr(service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace])

    async def approved(kind, draft_id, revision):
        found = get_db().execute("SELECT * FROM action_drafts WHERE id=?", (draft_id,)).fetchone()
        return Approved(dict(found), (workspace / found["path"]).read_bytes())

    monkeypatch.setattr(google_calendar, "check_action", approved)
    async def build(**tuning) -> SimpleNamespace:
        built = servers(**tuning)
        account_id = add_account(built, conductor)["account_id"]
        assert await run_check(account_id) in store.CONNECTED_STATUSES
        return SimpleNamespace(built=built, account_id=account_id, thread=conductor, workspace=workspace)

    return build


@pytest.fixture
async def host(make_host):
    return await make_host()


def _row(draft_id: str) -> dict:
    return dict(get_db().execute("SELECT * FROM action_drafts WHERE id=?", (draft_id,)).fetchone())


async def _draft(host, **fields) -> dict:
    args = {"to": ["pat@example.com"], "cc": ["lee@example.com"], "subject": "Lunch", "body": "Noon works?", **fields}
    out = await EmailDraftTool().execute(_thread_id=host.thread, account_id=host.account_id, **args)
    assert not out.startswith("Error"), out
    return json.loads(out)


async def _send(host, saved: dict) -> dict:
    text = (host.workspace / saved["path"]).read_text()
    with patch('events.delivery.deliver_to_thread', new_callable=AsyncMock):
        return await send_now(_artifact(saved), _shown(saved, text), _owner(host.thread))


def _no_leak(*texts: str) -> None:
    for text in texts:
        assert PASSWORD not in text and HOST_REPLY_MARKER not in text


async def test_a_draft_is_appended_to_the_hosts_drafts_folder_and_nothing_is_sent(host) -> None:
    saved = await _draft(host)
    [(folder, raw)] = host.built.imap.appended
    parsed = message_from_bytes(raw, policy=policy.default)
    assert folder == "Drafts" and host.built.smtp.sent == []
    assert parsed["From"] == ADDRESS and parsed["To"] == "pat@example.com" and parsed["Subject"] == "Lunch"
    assert _row(saved["draft_id"])["state"] == "open"


async def test_send_submits_over_smtp_to_every_recipient_and_keeps_a_sent_copy(host) -> None:
    saved = await _draft(host)
    out = await _send(host, saved)
    [(recipients, data)] = host.built.smtp.sent
    assert recipients == ["pat@example.com", "lee@example.com"]
    sent = message_from_bytes(data, policy=policy.default)
    assert sent["Subject"] == "Lunch" and sent["From"] == ADDRESS
    assert out == {'state': 'sent'}
    assert sent["Message-ID"].endswith("@" + ADDRESS.rpartition("@")[2] + ">")
    assert [folder for folder, _ in host.built.imap.appended] == ["Drafts", "Sent"]
    assert message_from_bytes(host.built.imap.appended[1][1], policy=policy.default)["Message-ID"] == sent["Message-ID"]
    assert _row(saved["draft_id"])["state"] == "sent"
    assert await _send(host, saved) == {"state": "sent"}
    assert len(host.built.smtp.sent) == 1


async def test_a_partly_refused_send_succeeds_and_names_only_the_refused_addresses(make_host, monkeypatch) -> None:
    host = await make_host(smtp={"refused_recipients": {"lee@example.com"}})
    saved = await _draft(host)
    notice = AsyncMock(return_value=True)
    monkeypatch.setattr('events.delivery.deliver_to_thread', notice)
    text = (host.workspace / saved['path']).read_text()
    out = await send_now(_artifact(saved), _shown(saved, text), _owner(host.thread))
    assert out == {'state': 'sent', 'not_delivered_to': ['lee@example.com']}
    assert host.built.smtp.sent[0][0] == ["pat@example.com"]
    assert _row(saved["draft_id"])["state"] == "sent"
    _no_leak(json.dumps(out))
    notice.assert_awaited_once()
    assert notice.await_args is not None
    assert 'These addresses did not get it: lee@example.com' in notice.await_args.args[2]
    assert notice.await_args.args[3]['not_delivered_to'] == ['lee@example.com']
    assert notice.await_args.kwargs['chip'] == "You sent the email to pat@example.com. lee@example.com didn't get it."


async def test_a_sender_refusal_reopens_the_draft_and_never_retries_submission(make_host) -> None:
    host = await make_host(smtp={"refuse_sender": True})
    saved = await _draft(host)
    out = await _send(host, saved)
    assert out == {"state": "failed", "reason": str(MailHostError(SENDER_REFUSED, host='mail.test'))}
    assert _row(saved["draft_id"])["state"] == "open"
    assert host.built.smtp.sent == [] and len(host.built.smtp.mail_from) == 1
    _no_leak(json.dumps(out))


async def test_a_sent_copy_is_always_appended_and_the_retired_host_flag_is_not_written(host) -> None:
    endpoints, _ = store.read(host.account_id, db=get_db())
    assert "smtp_saves_sent" not in endpoints.as_dict()
    saved = await _draft(host)
    await _send(host, saved)
    assert len(host.built.smtp.sent) == 1
    assert [folder for folder, _ in host.built.imap.appended] == ["Drafts", "Sent"]


async def test_a_missing_sent_copy_does_not_turn_a_delivered_send_into_a_failure(host, caplog, monkeypatch) -> None:
    saved = await _draft(host)
    host.built.imap.password = "changed-after-the-draft"
    # Isolate the post-send copy failure from the earlier required font read.
    from tools.mailhost_backend import MailHostBackend

    async def sent_html(_account_id):
        return []

    monkeypatch.setattr(MailHostBackend, "sent_html", staticmethod(sent_html))
    with caplog.at_level(logging.WARNING):
        out = await _send(host, saved)
    assert out == {"state": "sent"} and len(host.built.smtp.sent) == 1
    assert _row(saved["draft_id"])["state"] == "sent"
    _no_leak(json.dumps(out), caplog.text)


async def test_a_refused_password_sends_nothing_reopens_the_draft_and_turns_the_row_to_refused(host, monkeypatch) -> None:
    notified = []
    monkeypatch.setattr(mailhost_read, "notify_connected_apps_updated", lambda: notified.append(1))
    saved = await _draft(host)
    host.built.smtp.password = "changed-after-the-draft"
    out = await _send(host, saved)
    assert out['state'] == 'failed' and "didn’t accept this app password" in out['reason']
    assert host.built.smtp.sent == [] and _row(saved["draft_id"])["state"] == "open"
    found = row(host.account_id)
    assert found["check"]["status"] == store.REVOKED and found["state"] == "needs_sign_in" and notified
    _no_leak(json.dumps(out), found["raw"])


async def test_an_unreachable_smtp_server_sends_nothing_and_reopens_the_draft(host) -> None:
    saved = await _draft(host)
    host.built.smtp.close()
    out = await _send(host, saved)
    assert out['state'] == 'failed' and out['reason'].startswith('CORSIA couldn’t reach')
    assert _row(saved["draft_id"])["state"] == "open"
    assert host.built.smtp.sent == []


async def test_a_disconnect_after_data_stays_claimed_and_never_tries_the_next_port(make_host, authority, monkeypatch) -> None:
    host = await make_host(smtp={"drop_after_data": True})
    fallback = FakeSmtp(authority, user=ADDRESS, password=PASSWORD)
    endpoint, _ = store.read(host.account_id, db=get_db())
    store.write(host.account_id, type(endpoint)(**{**endpoint.__dict__, "smtp": Server("127.0.0.1")}), status=store.OK)
    monkeypatch.setattr(mailhost_endpoints, "SMTP_AUTO_PORTS", (host.built.smtp.port, fallback.port))
    try:
        saved = await _draft(host)
        out = await _send(host, saved)
        assert out == {'state': 'unconfirmed'}
        assert _row(saved["draft_id"])["state"] == "sending"
        assert len(host.built.smtp.sent) == 1 and fallback.sent == []
        assert await _send(host, saved) == {'state': 'sending'}
        assert fallback.sent == []
    finally:
        fallback.close()


async def test_an_invite_is_sent_as_an_icalendar_request_by_smtp(host) -> None:
    out = await CalendarDraftInviteTool().execute(
        _thread_id=host.thread, account_id=host.account_id, title="Planning", start="2026-10-27T10:00:00-07:00",
        end="2026-10-27T11:00:00-07:00", attendees=["pat@example.com"], description="Quarterly plan",
    )
    assert not out.startswith("Error"), out
    saved = json.loads(out)
    sent = await CalendarSendInviteTool().execute(_thread_id=host.thread, draft_id=saved["draft_id"], revision=saved["revision"])
    assert not sent.startswith("Error"), sent
    [(recipients, data)] = host.built.smtp.sent
    parsed = message_from_bytes(data, policy=policy.default)
    calendar = parsed.get_body(preferencelist=("calendar",))
    assert calendar is not None
    assert recipients == ["pat@example.com"] and calendar.get_content_type() == "text/calendar"
    text = calendar.get_content()
    assert "METHOD:REQUEST" in text and "SUMMARY:Planning" in text and "ATTENDEE:mailto:pat@example.com" in text
    assert _row(saved["draft_id"])["state"] == "sent"


async def test_the_password_is_in_no_draft_send_or_log_text(host, caplog) -> None:
    with caplog.at_level(logging.DEBUG):
        saved = await _draft(host)
        out = await _send(host, saved)
    _no_leak(json.dumps(saved), json.dumps(out), caplog.text, row(host.account_id)["raw"])
    for _, raw in host.built.imap.appended:
        assert PASSWORD.encode() not in raw
    for _, data in host.built.smtp.sent:
        assert PASSWORD.encode() not in data


async def test_new_mail_after_the_floor_is_delivered_as_a_mailhost_event_and_the_cursor_moves(host, monkeypatch) -> None:
    from connections.connected_accounts import get_account
    from connections.mail import email_screen

    for name in ("_accounts", "_inflight", "_due"):
        monkeypatch.setattr(poller, name, {})
    monkeypatch.setattr(poller, "_status", poller._fresh_status())

    def unavailable():
        raise email_screen.ScreenUnavailable("no local model")

    monkeypatch.setattr(email_screen, "_resolve_local_target", unavailable)
    delivered = []
    real_deliver = poller.deliver_platform_event_sync

    def deliver(connector, payload, **kwargs):
        delivered.append((connector, payload))
        return real_deliver(connector, payload, **kwargs)

    monkeypatch.setattr(poller, "deliver_platform_event_sync", deliver)
    await poller.poll_once(host.account_id)
    assert delivered == []
    new_uid = max(host.built.imap.messages) + 1
    host.built.imap.messages[new_uid] = next(iter(host.built.imap.messages.values()))
    await poller.poll_once(host.account_id)
    [(connector, payload)] = delivered
    assert connector == "mailhost" and payload["account_id"] == host.account_id
    assert payload["message_id"].endswith(f"-{new_uid}")
    assert get_account(host.account_id, db=get_db())["cursor"]["imap_uid"].endswith(f":{new_uid}")


async def test_a_password_the_poller_finds_refused_flips_the_row_and_polling_for_it_stops(host, monkeypatch) -> None:
    for name in ("_accounts", "_inflight", "_due"):
        monkeypatch.setattr(poller, name, {})
    monkeypatch.setattr(poller, "_status", poller._fresh_status())
    monkeypatch.setenv(poller.TEST_ENABLE_ENV, "1")
    notified = []
    monkeypatch.setattr(mailhost_read, "notify_connected_apps_updated", lambda: notified.append(1))
    await poller.run_cycle()
    assert row(host.account_id)["state"] == "connected"
    host.built.imap.password = "revoked-by-the-host"
    poller._due[host.account_id] = 0
    await poller.run_cycle()
    found = row(host.account_id)
    assert found["check"]["status"] == store.REVOKED and found["state"] == "needs_sign_in" and notified
    logins = [verb for _, verb in host.built.imap.commands].count("LOGIN")
    await poller.run_cycle()
    assert [verb for _, verb in host.built.imap.commands].count("LOGIN") == logins
    assert host.account_id not in poller._accounts


async def test_a_refused_save_leaves_the_hosts_drafts_copy(host) -> None:
    """The draft save guard's refusal (test_draft_save_guard) happens before any write, so the
    host's Drafts-folder copy is not touched."""
    from tests.test_draft_save_guard import _refusal

    saved = await _draft(host)
    assert len(host.built.imap.appended) == 1
    [(folder, first_copy)] = host.built.imap.appended
    path = host.workspace / saved["path"]
    path.write_text(path.read_text().replace("Noon works?", "Noon works? Changed by the person."))
    out = await EmailDraftTool().execute(
        _thread_id=host.thread, account_id=host.account_id, to=["pat@example.com"],
        subject="Lunch", body="The agent's stale text.", draft_id=saved["draft_id"])
    assert out == f"Error: {_refusal(saved['path'])}"
    assert host.built.imap.appended == [(folder, first_copy)]
    assert "Changed by the person." in path.read_text()
