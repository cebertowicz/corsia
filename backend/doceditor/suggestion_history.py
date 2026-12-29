"""Storage for accept receipts: which document states an accept went from and to.

The receipt is written before the document's text, so nothing that stops an accept between the text and
its decision can hide that the text may be in the document. Until the decision is saved the receipt is
unfinished: its ``decision_metadata`` is empty, and the open suggestions it covers name it in
``decision_event_id``. Its hashes prove something only while the file is one of its two texts, so the save that
is about to replace the text it left records that it landed. The transaction that saves the decisions settles it.
A settled receipt is what undo and redo read; an undone accept keeps its metadata, so it is never taken for an
unfinished one.

Which suggestions an event decided, and whether that decision stands, is read from doc_comments
(decision_event_id and decision).
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from infra.database import write_transaction

UNFINISHED = "{}"
LANDED = "[]"
"""Unfinished, and a later save found its text in the document (``note_landed``)."""
_landed_unsaved: set[str] = set()
"""Receipts found landed while the database refused to record it; a restart forgets them."""
_PER_QUERY = 900
"""Ids bound in one statement; SQLite allows 32,766 parameters."""


class ReceiptMoved(Exception):
    """Another accept stored its receipt, or a decision, on a suggestion after this accept read it."""


@dataclass(frozen=True)
class Accept:
    """One accept whose text is in the document, handed to the write that records its decisions."""

    event_id: str
    undoable: bool = False
    """Whether its receipt holds the text before and after exactly these suggestions."""
    earlier: tuple[str, ...] = ()
    """Unfinished receipts of earlier tries, dropped once no suggestion names them."""
    kept: dict[str, str] = field(default_factory=dict)
    """The unfinished receipt each rejected suggestion goes on naming: its text is still in the document if it is
    re-opened."""

    def event_of(self, comment_id: str) -> str:
        return self.kept.get(comment_id, self.event_id)


def start_accept(
    db: sqlite3.Connection, event_id: str, artifact_id: str, named: dict[str, str | None], before: str, after: str,
) -> None:
    """Write the unfinished receipt and name it on its suggestions. Not an edit of the comments: nothing is announced.

    ``named`` holds the event each suggestion named when this accept read it. One that has moved on since may have its
    text in the document already, so the whole receipt is refused.
    """
    db.execute(
        "INSERT INTO doc_suggestion_history "
        "(event_id, artifact_id, decision_metadata, before_sha256, after_sha256) "
        "VALUES (?, ?, ?, ?, ?)",
        (event_id, artifact_id, UNFINISHED, before, after),
    )
    for comment_id, read in named.items():
        moved = db.execute(
            "UPDATE doc_comments SET decision_event_id=? WHERE id=? AND decision IS NULL AND decision_event_id IS ?",
            (event_id, comment_id, read)).rowcount != 1
        if moved:
            raise ReceiptMoved(comment_id)


def withdraw_accept(db: sqlite3.Connection, event_id: str, carried: dict[str, str | None]) -> None:
    """Take back a receipt whose text never reached the document; ``carried`` is what each suggestion named before."""
    db.executemany(
        "UPDATE doc_comments SET decision_event_id=? WHERE id=? AND decision IS NULL AND decision_event_id=?",
        [(before, comment_id, event_id) for comment_id, before in carried.items()])
    db.execute("DELETE FROM doc_suggestion_history WHERE event_id=?", (event_id,))


def note_landed(db: sqlite3.Connection, artifact_id: str, replaced: Callable[[], str]) -> None:
    """Before a save replaces the document: mark each unfinished receipt whose text the document holds now.

    ``replaced`` gives the hash of the text being replaced; it is called only when there is such a receipt.
    """
    waiting = db.execute(
        "SELECT DISTINCT event_id, after_sha256 FROM doc_comments JOIN doc_suggestion_history ON event_id=decision_event_id "
        "WHERE doc_comments.artifact_id=? AND decision_event_id IS NOT NULL AND decision_metadata=?",
        (artifact_id, UNFINISHED)).fetchall()
    if not waiting:
        return
    now = replaced()
    landed = [(LANDED, event_id, UNFINISHED) for event_id, after in waiting if after == now]
    if landed:
        _landed_unsaved.update(event_id for _, event_id, _ in landed)
        with write_transaction(db, scope="note_landed_accept") as connection:
            connection.executemany(
                "UPDATE doc_suggestion_history SET decision_metadata=? WHERE event_id=? AND decision_metadata=?", landed)


def attach_unfinished(db: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    """Give each row its unfinished receipt under ``_unfinished_accept``, or None. Reads by primary key."""
    events = list({row["decision_event_id"] for row in rows if row.get("decision_event_id")})
    found: dict[str, dict[str, Any]] = {}
    for at in range(0, len(events), _PER_QUERY):
        part = events[at:at + _PER_QUERY]
        for receipt in db.execute(
            "SELECT event_id, before_sha256, after_sha256, decision_metadata FROM doc_suggestion_history "
            f"WHERE event_id IN ({','.join('?' * len(part))}) AND decision_metadata IN (?,?)", (*part, UNFINISHED, LANDED),
        ).fetchall():
            found[receipt["event_id"]] = {
                "before": receipt["before_sha256"], "after": receipt["after_sha256"],
                "landed": receipt["decision_metadata"] == LANDED or receipt["event_id"] in _landed_unsaved}
    for row in rows:
        row["_unfinished_accept"] = found.get(row.get("decision_event_id") or "")


def settle_accept(db: sqlite3.Connection, accept: Accept, rows: list[dict[str, Any]]) -> None:
    """Settle an accept in the transaction that saved its decisions: keep the receipt undo needs, drop the rest."""
    if accept.undoable:
        fields = ('decided_by', 'decided_by_thread_id', 'decided_at', 'decided_in_bulk')
        metadata = {row['id']: {field: row.get(field) for field in fields} for row in rows}
        db.execute("UPDATE doc_suggestion_history SET decision_metadata=? WHERE event_id=?",
                   (json.dumps(metadata), accept.event_id))
    else:
        db.execute("DELETE FROM doc_suggestion_history WHERE event_id=?", (accept.event_id,))
    db.executemany(
        "DELETE FROM doc_suggestion_history WHERE event_id=? AND decision_metadata IN (?,?) "
        "AND NOT EXISTS (SELECT 1 FROM doc_comments WHERE decision_event_id=event_id)",
        [(event_id, UNFINISHED, LANDED) for event_id in accept.earlier])
