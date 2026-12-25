"""Which backend serves one email account: the one place a provider name picks Gmail or a mail host.

Every email and invite tool resolves the account, asks :func:`backend_for` for its backend and calls
it; nothing else branches on the provider. A backend supplies only what differs by host: reading,
the draft's reply target and host copy, delivery through the shared claimed-delivery lifecycle
(``tools.action_delivery``), and the calendar list. Microsoft mail has its own tools.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Any, Protocol

from connections.account_errors import AccountError
from connections.calendar_document import Invite
from connections.connected_accounts import GOOGLE_PROVIDER, MAILHOST_PROVIDER
from connections.mail.conversation import ConversationEmail
from connections.mail.received_attachments import Attachment
from tools.action_gate import Approved
from tools.mail_guard import Message
from tools.gmail_backend import GMAIL
from tools.mailhost_backend import MAIL_HOST

NO_BACKEND = "This account can't be used for email or invitations here."


@dataclass(frozen=True)
class Gate:
    """What one tool says at each step of the reviewed-draft lifecycle, whichever account sends."""

    label: str
    still_sending: str
    claim_error: str


class MailReader(Protocol):
    """Searching and reading one account's mail (``gmail_read`` or ``mailhost.read``)."""

    async def search(self, account_id: str, query: str, max_results: int) -> list[Any]: ...

    async def fetch(self, account_id: str, message_id: str) -> Any: ...

    def check_message_id(self, value: object, account_id: str) -> str: ...

    async def attachment_bytes(self, account_id: str, message_id: str, attachments: Sequence[Attachment]) -> list[bytes | None]:
        """Each listed attachment's bytes, None for one that could not be fetched."""


class MailBackend(Protocol):
    @property
    def read(self) -> MailReader: ...

    async def draft_metadata(
        self, account: dict, existing: dict | None, reply_id: object,
    ) -> tuple[dict, str]:
        """``(target, signature)`` for a draft about to be saved."""

    async def guard_data(
        self, account_id: str, message_id: str, since: datetime | None = None,
    ) -> tuple[Message, list[Message], list[Message], int]:
        """Read the target, relevant arrivals and the sender's 30-day email count."""

    async def fetch_body(self, account_id: str, message_id: str) -> str:
        """Fetch the body for one guard evidence message or reply quote."""

    async def conversation(self, account_id: str, target: dict) -> list[ConversationEmail]:
        """Every email of the conversation a saved reply draft answers, with its text, read in one go."""

    async def sent_html(self, account_id: str) -> list[str]:
        """HTML from at most five recent messages sent by this account."""

    async def attachment_limit(self, account_id: str) -> tuple[int | None, bool]:
        """Known limit in bytes, and whether it applies to the entire encoded message."""

    async def keep_draft_copy(self, account: dict, text: str, target: dict, previous: dict) -> str | None:
        """Mirror the saved draft on the host; a note when the copy fell short, never an error."""

    async def send_email(self, approved: Approved, account: dict, message: EmailMessage, target: dict, gate: Gate) -> str:
        """Deliver an approved email once; the tool result."""

    async def send_invite(self, approved: Approved, account: dict, invite: Invite, gate: Gate) -> str:
        """Deliver an approved invite once; the tool result."""

    async def list_events(
        self, account_id: str, calendar_id: str, time_min: str, time_max: str, start: datetime, end: datetime,
    ) -> dict[str, Any]:
        """The calendar_list result; ``ValueError`` for a request this host can't answer."""


_BACKENDS: dict[str, MailBackend] = {GOOGLE_PROVIDER: GMAIL, MAILHOST_PROVIDER: MAIL_HOST}


def backend_for(account: dict) -> MailBackend:
    """The backend for a resolved email account; :class:`AccountError` for a provider no backend serves."""
    backend = _BACKENDS.get(str(account.get("provider")))
    if backend is None:
        raise AccountError(NO_BACKEND)
    return backend
