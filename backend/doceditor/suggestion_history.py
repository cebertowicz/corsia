"""Storage for non-live suggestion decision history.

The decision writer owns the surrounding transaction: a history entry and its decisions
must either both be recorded or neither be recorded. Which suggestions an event decided, and
whether that decision stands, is read from doc_comments (decision_event_id and decision).

An accept also leaves a mark per suggestion before it writes the document: the hashes of the text it goes from and to.
The write that saves the decision clears it. While a mark is left, a document that is still exactly the text it goes to
already holds the suggestion, so accepting again only records the decision. Any other text proves nothing, and the
suggestion is applied as if there were no mark.
"""

import hashlib
import json
import sqlite3
from typing import Any

from loguru import logger

from infra.database import get_db, write_transaction

_PER_QUERY = 900
"""Ids bound in one statement; SQLite allows 32,766 parameters."""


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _mark(comment_id: str) -> str:
    """The key of a suggestion's mark. No comment carries it as its event, so undo and redo never read one."""
    return f"started:{comment_id}"


def mark_accepts(artifact_id: str, ids: list[str], before: str, after: str) -> None:
    """Mark each suggestion as being accepted from ``before`` to ``after``; raises when it can't be saved."""
    db = get_db()
    try:
        with write_transaction(db, scope="start_suggestion_accept") as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO doc_suggestion_history "
                "(event_id, artifact_id, decision_metadata, before_sha256, after_sha256) VALUES (?, ?, '{}', ?, ?)",
                [(_mark(comment_id), artifact_id, before, after) for comment_id in ids])
    finally:
        db.close()


def clear_marks(db: sqlite3.Connection, ids: list[str]) -> None:
    """In the transaction that saves these suggestions' accepted decisions."""
    db.executemany("DELETE FROM doc_suggestion_history WHERE event_id=?", [(_mark(comment_id),) for comment_id in ids])


def marked_texts(ids: list[str]) -> dict[str, str]:
    """The hash of the text each suggestion's stopped accept was writing, for those that have one. Reads by primary key."""
    keys = {_mark(comment_id): comment_id for comment_id in ids}
    names = list(keys)
    db = get_db()
    try:
        return {keys[row["event_id"]]: row["after_sha256"] for at in range(0, len(names), _PER_QUERY) for row in db.execute(
            "SELECT event_id, after_sha256 FROM doc_suggestion_history WHERE event_id IN "
            f"({','.join('?' * len(names[at:at + _PER_QUERY]))})", names[at:at + _PER_QUERY]).fetchall()}
    finally:
        db.close()


def already_in(marked: dict[str, str], text: str) -> set[str]:
    """The suggestions whose stopped accept left exactly this text."""
    if not marked:
        return set()
    now = text_hash(text)
    held = {comment_id for comment_id, after in marked.items() if after == now}
    if held:
        logger.warning("Finishing an earlier accept of {}: the document already holds it", ", ".join(sorted(held)))
    return held


def record_history(
    db: sqlite3.Connection, event_id: str, artifact_id: str, rows: list[dict[str, Any]], before: str, after: str,
) -> None:
    fields = ('decided_by', 'decided_by_thread_id', 'decided_at', 'decided_in_bulk')
    metadata = {row['id']: {field: row.get(field) for field in fields} for row in rows}
    db.execute(
        "INSERT INTO doc_suggestion_history "
        "(event_id, artifact_id, decision_metadata, before_sha256, after_sha256) "
        "VALUES (?, ?, ?, ?, ?)",
        (event_id, artifact_id, json.dumps(metadata), before, after),
    )
