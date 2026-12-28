"""Record comment reopens and document edits in existing feedback batches."""

from __future__ import annotations

from pathlib import Path

from doceditor import delivery_preference, feedback_comments, feedback_edits
from doceditor.feedback_batch_core import (
    add_comment_item, open_batch, person_comment_lane, touch_batch, utc_now,
)
from doceditor.feedback_edit_preparation import prepare_edit
from doceditor.feedback_state import USER_AUTHOR_ID


def record_reopen(
    db,
    comment: dict,
    *,
    user_id: str,
    user_display: str,
    delivery_policy: str,
    now: str | None = None,
) -> tuple[str, ...]:
    """Queue a user's resolved-comment re-open to the document's recipients, in the lane the person chose.

    It reaches the same agents a new comment on the document would. A re-opened image-region comment queues
    as a new one does (``person_comment_lane``).
    """
    if not user_id:
        return ()
    delivery_policy = person_comment_lane(delivery_policy, region=comment.get("region_x") is not None)
    at = now or utc_now()
    batch_ids = []
    for recipient_id in feedback_comments.document_recipients(db, comment):
        batch_id = open_batch(
            db,
            author_kind="user",
            author_id=USER_AUTHOR_ID,
            artifact_id=str(comment["artifact_id"]),
            recipient_id=recipient_id,
            delivery_policy=delivery_policy,
            now=at,
        )
        add_comment_item(
            db,
            batch_id=batch_id,
            comment_id=str(comment["id"]),
            author_kind="user",
            delivery_policy=delivery_policy,
            now=at,
            event="reopened",
            event_by=user_display.strip() or user_id,
        )
        batch_ids.append(batch_id)
    return tuple(batch_ids)


def record_edit(
    db,
    *,
    artifact_id: str,
    recipient_id: str,
    author_kind: str,
    author_id: str,
    actor_display: str,
    path: Path,
    before: bytes,
    after: bytes,
    at: str | None = None,
    prepared: dict | None = None,
) -> str:
    """Coalesce one substantive non-owner save into the canonical feedback batch.

    An agent's save is immediate. A person's save takes the lane the owner of the document's thread has chosen
    ("Deliver immediately"), read here at write time, so a save that publishes after the editor's socket has closed
    still lands in the lane the person had set. Suggestion accepts write through here and share it. In the immediate
    lane each save restarts the EDIT_IDLE wait, so one stretch of typing reaches the owner as one batch.
    """
    if author_kind not in {"agent", "user"}:
        raise ValueError("edit feedback author_kind must be 'agent' or 'user'")
    if prepared is None:
        prepared = prepare_edit(
            db,
            artifact_id=artifact_id,
            recipient_id=recipient_id,
            author_kind=author_kind,
            author_id=author_id,
            actor_display=actor_display,
            path=path,
            before=before,
            after=after,
        )
    now = at or utc_now()
    lane = delivery_preference.lane_for_edit(db, author_kind, recipient_id)
    batch_id = open_batch(
        db,
        author_kind=author_kind,
        author_id=author_id,
        artifact_id=artifact_id,
        recipient_id=recipient_id,
        delivery_policy=lane,
        now=now,
    )
    item_delta = feedback_edits.record_edit_item(
        db,
        batch_id=batch_id,
        now=now,
        prepared=prepared,
    )
    touch_batch(
        db,
        batch_id,
        author_kind=author_kind,
        delivery_policy=lane,
        now=now,
        item_delta=item_delta,
        edit=True,
    )
    return batch_id
