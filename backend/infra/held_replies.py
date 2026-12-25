"""Held replies: a Local only agent's message to a cloud-bound recipient, stored until the person decides.

The row keeps the exact bytes that approval delivers. ``plans.held_attention.pending`` is the one
reader of what waits on the person.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from infra.database import get_db, write_transaction
from infra.time import utc_now_iso

HELD = "held"
APPROVED = "approved"
SENT = "sent"
DECLINED = "declined"
NOT_SENT = "not_sent"
DELIVERY_KEY_PREFIX = "held-reply:"
# Before the id of a queued message that was taken back: a retry of that send finds its hold by it.
TAKEN_BACK_PREFIX = "taken-back:"
# True for a message ``m`` from thread ``s`` that the person approved: ``delivery_key``, read from the
# message's side. Each half finds its one row by an index, however many replies were ever held. An
# approval whose delivery couldn't be confirmed is back in ``held`` with its error, and still counts.
APPROVED_MESSAGE_SQL = (
    f"EXISTS (SELECT 1 FROM held_replies h WHERE (h.state IN ('{APPROVED}','{SENT}') "
    f"OR (h.state='{HELD}' AND h.error IS NOT NULL)) AND ("
    "(h.sender_thread_id=s.id AND h.recipient_thread_id=m.thread_id AND h.idempotency_key=m.id) OR "
    f"(h.id=substr(m.id,{len(DELIVERY_KEY_PREFIX) + 1}) AND m.id='{DELIVERY_KEY_PREFIX}'||h.id)))"
)


def recipient_label(title: str | None) -> str:
    """The recipient as the person reads it: a name that doesn't say it is an agent gets "the … agent"."""
    name = (title or "").strip()
    if not name:
        return "the recipient"
    if "agent" in name.lower() or "conductor" in name.lower():
        return name
    return f"the {name} agent"



def hold(
    *, user_id: str, sender_thread_id: str, recipient_thread_id: str, text: str, via: str,
    plan_node_id: str | None = None, idempotency_key: str | None = None, version: str | None = None,
    db: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Store one message for the person's decision; a retry with the same key returns the first row.

    That includes a send that was first queued under the key and then taken back.
    """
    key = (idempotency_key or "").strip() or None
    with write_transaction(db, scope="hold_reply") as connection:
        if key is not None:
            existing = connection.execute(
                "SELECT * FROM held_replies WHERE sender_thread_id=? AND recipient_thread_id=? "
                "AND idempotency_key IN (?,?)",
                (sender_thread_id, recipient_thread_id, key, f"{TAKEN_BACK_PREFIX}{key}"),
            ).fetchone()
            if existing is not None:
                return {**dict(existing), "duplicate": True}
        recipient = connection.execute(
            "SELECT title FROM threads WHERE id=?", (recipient_thread_id,),
        ).fetchone()
        row = {
            "id": str(uuid.uuid4()), "user_id": user_id, "sender_thread_id": sender_thread_id,
            "recipient_thread_id": recipient_thread_id,
            "recipient_title": recipient["title"] if recipient is not None else None,
            "text": text, "via": via,
            "plan_node_id": plan_node_id,
            "idempotency_key": key, "state": HELD, "error": None,
            "created_at": utc_now_iso(), "decided_at": None, "version": version,
        }
        connection.execute(
            f"INSERT INTO held_replies ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
            tuple(row.values()),
        )
    return {**row, "duplicate": False}


def get(held_id: str, user_id: str, *, db: sqlite3.Connection) -> dict[str, Any] | None:
    """One of the user's held replies, in any state."""
    row = db.execute(
        "SELECT * FROM held_replies WHERE id=? AND user_id=?", (held_id, user_id),
    ).fetchone()
    return None if row is None else dict(row)


def was_taken_back(sender_thread_id: str, recipient_thread_id: str, key: str | None) -> bool:
    """Whether the send with this key was queued, then taken back to wait for the person.

    Its retry gets that hold's answer even if the recipient now runs on a local model; sending it
    again would deliver the message twice once the person approves.
    """
    key = (key or "").strip()
    if not key:
        return False
    db = get_db()
    try:
        return db.execute(
            "SELECT 1 FROM held_replies WHERE sender_thread_id=? AND recipient_thread_id=? "
            "AND idempotency_key=?",
            (sender_thread_id, recipient_thread_id, f"{TAKEN_BACK_PREFIX}{key}"),
        ).fetchone() is not None
    finally:
        db.close()


def delivery_key(held: dict[str, Any]) -> str:
    """The message id an approval delivers under: the sender's own key, or the hold's.

    A message that was taken back needs the hold's: an open page never draws a removed id again.
    """
    key = held["idempotency_key"]
    if key and not key.startswith(TAKEN_BACK_PREFIX):
        return key
    return f"{DELIVERY_KEY_PREFIX}{held['id']}"


def recover_interrupted() -> None:
    """Return approvals interrupted by a restart to the person's attention."""
    from infra.held_reply_messages import RESTART_ERROR

    with write_transaction(None, scope="recover_held_replies") as connection:
        connection.execute(
            "UPDATE held_replies SET state=?, error=?, error_ref=NULL, decided_at=NULL WHERE state=?",
            (HELD, RESTART_ERROR, APPROVED),
        )


def settle(
    held_id: str, *, expect: str, state: str, error: str | None = None, error_ref: str | None = None,
    db: sqlite3.Connection | None = None,
) -> bool:
    """Move one row from ``expect`` to ``state``; False when another decision got there first."""
    with write_transaction(db, scope="settle_held_reply") as connection:
        moved = connection.execute(
            "UPDATE held_replies SET state=?, error=?, error_ref=?, "
            "text=CASE WHEN ? IN ('sent','declined','not_sent') THEN '' ELSE text END, "
            "decided_at=CASE WHEN ?='held' THEN NULL ELSE ? END WHERE id=? AND state=?",
            (state, error, error_ref, state, state, utc_now_iso(), held_id, expect),
        )
        if moved.rowcount == 1 and expect == HELD and state != HELD:
            from plans import public

            public.ask_place_settle.held_reply_settled(connection, held_id, state)
    return moved.rowcount == 1
