"""What an agent's send left out: comments their batch dropped instead of delivering.

A comment refused as Local only, or a reply to someone who has left its thread, leaves its
batch for good when the batch is delivered. The batch then reads delivered, or empty when
nothing is left, so the sender's answer compares its items before and after the send.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Withheld:
    """The comments one recipient didn't get, and why."""

    recipient_id: str
    comment_ids: tuple[str, ...]
    reason: str


def waiting(db, author_id: str, artifact_id: str) -> dict[str, tuple[str, frozenset[str]]]:
    """Each unsent batch this agent has on one document: its recipient and its comments."""
    rows = db.execute(
        """SELECT batch.id,batch.recipient_id,item.comment_id
             FROM doc_feedback_batches batch
             LEFT JOIN doc_feedback_batch_items item ON item.batch_id=batch.id
            WHERE batch.state IN ('open','undelivered') AND batch.author_kind='agent'
              AND batch.author_id=? AND batch.artifact_id=?
            ORDER BY batch.opened_at,batch.id""",
        (author_id, artifact_id),
    ).fetchall()
    found: dict[str, tuple[str, frozenset[str]]] = {}
    for batch_id, recipient_id, comment_id in rows:
        _recipient, comments = found.get(batch_id, (recipient_id, frozenset()))
        found[batch_id] = (recipient_id, comments | {comment_id} if comment_id else comments)
    return found


def after_send(db, author_id: str, before: dict[str, tuple[str, frozenset[str]]]) -> tuple[bool, list[Withheld]]:
    """Whether any of those batches reached its recipient, and what each one left out."""
    rows = db.execute(
        f"""SELECT batch.id,batch.delivery_outcome,item.comment_id
              FROM doc_feedback_batches batch
              LEFT JOIN doc_feedback_batch_items item ON item.batch_id=batch.id
             WHERE batch.id IN ({','.join('?' * len(before))})""",
        tuple(before),
    ).fetchall()
    reached = any(outcome in ("node", "ui") for _batch_id, outcome, _comment_id in rows)
    kept = {(batch_id, comment_id) for batch_id, _outcome, comment_id in rows}
    withheld: list[Withheld] = []
    for batch_id, (recipient_id, comments) in before.items():
        if gone := tuple(sorted(comment for comment in comments if (batch_id, comment) not in kept)):
            withheld.append(Withheld(recipient_id, gone, _reason(db, author_id, recipient_id)))
    return reached, withheld


def _reason(db, author_id: str, recipient_id: str) -> str:
    from doceditor.comment_recipients import locality_disposition

    sender = db.execute("SELECT id,local_only,project_id FROM threads WHERE id=?", (author_id,)).fetchone()
    # The delivery already counted this refusal; read its sentence again without counting it twice.
    if refusal := locality_disposition(db, {}, recipient_id, sender, emit=False):
        return refusal
    row = db.execute("SELECT title FROM threads WHERE id=?", (recipient_id,)).fetchone()
    return f"{(row['title'] if row else None) or recipient_id} has left that comment thread, so the reply wasn't delivered."
