"""The saved relay connection: where the relay is, and whose measurements it carries. ``relay_client`` runs it."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from loguru import logger

from infra.database import get_db, write_transaction
from infra.settings import get_setting, set_setting

SETTING = "relay_connection"


@dataclass(frozen=True)
class Connection:
    """One configured relay: where it is, and the agent and person its measurements belong to."""

    address: str
    agent_thread_id: str
    user_id: str


def address_problem(address: object) -> str | None:
    """Why ``address`` can't be a relay's, or None. Plain ``ws`` is for this machine only."""
    try:
        # urlsplit quietly drops line breaks and tabs, so what it approves could differ from what is saved.
        parts = urlsplit(address) if (
            isinstance(address, str) and address.isascii() and address.isprintable() and " " not in address
        ) else None
        port_ok = parts is not None and (parts.port is None or parts.port > 0)
    except ValueError:
        port_ok = False
        parts = None
    if (parts is None or not port_ok or not parts.hostname
            or parts.username is not None or parts.query or parts.fragment):
        return "address must look like wss://relay.example.com/v1/connect"
    if parts.scheme == "wss" or (parts.scheme == "ws" and parts.hostname == "127.0.0.1"):
        return None
    return "address must start with wss://"


def saved() -> Connection | None:
    """The configured connection. One this version can't read counts as none, so it can be set up or removed."""
    value = get_setting(SETTING, db=get_db())
    try:
        return Connection(**value) if value else None
    except TypeError:
        logger.error("the saved relay connection isn't in a form this version knows")
        return None


def save(connection: Connection) -> None:
    set_setting(SETTING, asdict(connection))


def forget() -> None:
    with write_transaction(None, scope="forget_relay_connection") as db:
        db.execute("DELETE FROM settings WHERE key=?", (SETTING,))
