"""The copies a Retry sends for an ended input, and how to find the newest one."""

from __future__ import annotations

import sqlite3
import uuid

# The columns that say where an input's delivery stands, as chat reads them off its row.
DELIVERY_COLUMNS = ('delivery_state', 'delivery_error', 'write_outcome', 'active_turn_id')

# The states a Retry may send a copy from; an input in any other state runs, or ran, itself.
ENDED_ATTEMPT_STATES = frozenset({"failed", "ambiguous", "cancelled"})


class RetriedInputRuns(Exception):
    """The input went back in the queue after a Retry read it as ended, so no copy was saved."""


def retry_id(message_id: str) -> str:
    """The id of the one copy a Retry of this input sends; a second press finds it instead of sending again."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"corsia:retry:{message_id}"))


def retried_inputs(db: sqlite3.Connection, message_ids: list[str]) -> set[str]:
    """Which of these inputs already have a Retry copy, which runs in their place."""
    copies = {retry_id(message_id): message_id for message_id in message_ids}
    marks = ",".join("?" * len(copies))
    return {copies[row[0]] for row in db.execute(f"SELECT id FROM messages WHERE id IN ({marks})", tuple(copies))}


def require_ended_original(db: sqlite3.Connection, thread_id: str, metadata: dict | None) -> None:
    """Refuse a Retry copy, in the transaction that would save it, when its original runs itself.

    Raises:
        RetriedInputRuns: The original is queued again, or has been delivered since.
    """
    original = (metadata or {}).get("retried_from_message_id")
    if original is None:
        return
    row = db.execute("SELECT delivery_state FROM messages WHERE id=? AND thread_id=?", (original, thread_id)).fetchone()
    if row is not None and row[0] not in ENDED_ATTEMPT_STATES:
        raise RetriedInputRuns(original)


def newest_attempt_delivery(db: sqlite3.Connection, thread_id: str, message_id: str, delivery: dict) -> dict:
    """The delivery columns of this input's newest Retry copy, all read off that one row; its own when it has none."""
    while True:
        row = db.execute(
            f"SELECT id,{','.join(DELIVERY_COLUMNS)} FROM messages WHERE id=? AND thread_id=?",
            (retry_id(message_id), thread_id),
        ).fetchone()
        if row is None:
            return delivery
        message_id, delivery = row[0], dict(zip(DELIVERY_COLUMNS, row[1:]))
