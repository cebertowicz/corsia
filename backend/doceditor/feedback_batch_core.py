"""Lane names, deadlines and open-batch writes shared by every feedback-batch module."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

import infra.sweep_wake as sweep_wake
from infra.write_effects import after_commit

USER_IDLE = 120
IMMEDIATE_IDLE = 5
# A person's typing pauses mid-thought for 5-15 s; a separate edit comes a minute or more later.
EDIT_IDLE = 30
IMMEDIATE = "immediate"
DOCUMENT_HELD = "document-held"
IMAGE_HELD = "image-held"
HELD_POLICIES = (DOCUMENT_HELD, IMAGE_HELD)
# The lanes a person may name for a document comment. The server puts a held image-region comment in IMAGE_HELD.
# Typing owns the one spelling (a Literal cannot name the constants above), so requests and handlers import it from here.
PersonDocumentLane = Literal["immediate", "document-held"]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def person_comment_lane(requested: str, *, region: bool) -> str:
    """The lane a person's new comment or re-open queues in: an image-region comment that is to be held waits in the image lane."""
    return IMAGE_HELD if region and requested == DOCUMENT_HELD else requested


def _after(value: str, seconds: int) -> str:
    return (datetime.fromisoformat(value) + timedelta(seconds=seconds)).isoformat()


def new_deadline(author_kind: str, delivery_policy: str, now: str, *, edit: bool = False) -> str:
    """When a batch closes: an agent's at once, a person's comment after a short idle, an edit once they pause.

    An agent's batch is due when written; the sweep woken after its commit delivers it.
    """
    if author_kind == "agent":
        return now
    if delivery_policy != IMMEDIATE:
        return _after(now, USER_IDLE)
    return _after(now, EDIT_IDLE if edit else IMMEDIATE_IDLE)


def _validate_policy(author_kind: str, delivery_policy: str) -> str:
    if author_kind == "agent":
        return IMMEDIATE
    if delivery_policy not in {IMMEDIATE, DOCUMENT_HELD, IMAGE_HELD}:
        raise ValueError("invalid user feedback delivery policy")
    return delivery_policy


def open_batch(
    db,
    *,
    author_kind: str,
    author_id: str,
    artifact_id: str,
    recipient_id: str,
    delivery_policy: str,
    now: str,
) -> str:
    """Return the canonical open batch for one author, artifact, recipient, and lane."""
    delivery_policy = _validate_policy(author_kind, delivery_policy)
    row = db.execute(
        """SELECT id FROM doc_feedback_batches
           WHERE author_kind=? AND author_id=? AND artifact_id=?
             AND recipient_id=? AND delivery_policy=? AND state='open'""",
        (author_kind, author_id, artifact_id, recipient_id, delivery_policy),
    ).fetchone()
    if row is not None:
        return str(row["id"])
    batch_id = str(uuid.uuid4())
    db.execute(
        """INSERT INTO doc_feedback_batches
           (id,artifact_id,author_kind,author_id,recipient_id,delivery_policy,state,
            opened_at,last_item_at,closes_at,item_count,created_at,updated_at)
           VALUES (?,?,?,?,?,?,'open',?,?,?,0,?,?)""",
        (
            batch_id, artifact_id, author_kind, author_id, recipient_id, delivery_policy,
            now, now, new_deadline(author_kind, delivery_policy, now), now, now,
        ),
    )
    # A new deadline can be earlier than the one the continuation loop is sleeping toward.
    after_commit(db, sweep_wake.sweep_soon)
    return batch_id


def touch_batch(
    db,
    batch_id: str,
    *,
    author_kind: str,
    delivery_policy: str,
    now: str,
    item_delta: int,
    edit: bool = False,
) -> None:
    db.execute(
        """UPDATE doc_feedback_batches
           SET last_item_at=?,closes_at=?,closed_reason=NULL,
               item_count=item_count+?,updated_at=? WHERE id=?""",
        (now, new_deadline(author_kind, delivery_policy, now, edit=edit), item_delta, now, batch_id)
    )


def add_comment_item(
    db,
    *,
    batch_id: str,
    comment_id: str,
    author_kind: str,
    delivery_policy: str,
    now: str,
    event: str | None = None,
    event_by: str | None = None,
) -> bool:
    """Add one comment item once and keep the batch deadline/count in sync."""
    inserted = db.execute(
        """INSERT OR IGNORE INTO doc_feedback_batch_items
           (batch_id,comment_id,event,event_at,event_by) VALUES (?,?,?,?,?)""",
        (batch_id, comment_id, event, now if event else None, event_by),
    )
    if not inserted.rowcount:
        return False
    touch_batch(
        db, batch_id, author_kind=author_kind, delivery_policy=delivery_policy, now=now, item_delta=1,
    )
    return True


def recount_and_close_if_empty(db, batch_id: str, now: str) -> None:
    """Recount one batch's comment and edit items after items were removed: stamp the count, or delete the empty batch."""
    remaining = db.execute(
        "SELECT COUNT(*) FROM doc_feedback_batch_items WHERE batch_id=?", (batch_id,)
    ).fetchone()[0] + db.execute(
        "SELECT COUNT(*) FROM doc_feedback_edit_items WHERE batch_id=?", (batch_id,)
    ).fetchone()[0]
    if remaining:
        db.execute(
            "UPDATE doc_feedback_batches SET item_count=?,updated_at=? WHERE id=?",
            (remaining, now, batch_id),
        )
    else:
        db.execute("DELETE FROM doc_feedback_batches WHERE id=?", (batch_id,))


def holds_rows(db, artifact_id: str) -> bool:
    """True when this document already has feedback batches (`doceditor.comment_transfer`)."""
    return db.execute(
        "SELECT 1 FROM doc_feedback_batches WHERE artifact_id=? LIMIT 1", (artifact_id,)
    ).fetchone() is not None


def move_identity(db, *, from_artifact_id: str, to_artifact_id: str) -> int:
    """Carry this document's feedback batches to the identity that replaces it; returns how many.

    A batch is one author's ask of one recipient about one document, and nothing in it or its items
    is keyed by document beyond ``artifact_id`` itself. The successor holds no batch of its own, so
    a batch that was due before a promote is due at the same time on the promoted document, with its
    comment items, its coalesced edit item, its count and its state unchanged.
    """
    return db.execute(
        "UPDATE doc_feedback_batches SET artifact_id=? WHERE artifact_id=?",
        (to_artifact_id, from_artifact_id),
    ).rowcount
