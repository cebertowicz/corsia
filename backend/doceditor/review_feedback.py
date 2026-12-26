"""The ordinary reviewer send, with admission for a disposable review fork."""

from __future__ import annotations

import json
from collections import defaultdict

from doceditor import comment_recipients, feedback_batches, feedback_state
from doceditor.review_lifecycle import admit_feedback, submit_without_batch


def send_document_feedback(db, reviewer_id: str, artifact_id: str) -> tuple[bool, list[str], list[dict]]:
    """Send every open batch and retry pending delivery, just as the reviewer does."""
    identity = dict(author_kind="agent", author_id=reviewer_id, artifact_id=artifact_id)
    pending = feedback_state.has_pending_for_document(db, **identity)
    woken = feedback_batches.close_for_document(db, **identity, reason="submit")
    woken.extend(feedback_batches.retry_for_document(
        db, **identity, delivery_policy=feedback_batches.IMMEDIATE,
    ))
    undelivered = feedback_state.undelivered_for_document(db, **identity)
    if not undelivered:
        woken.extend(submit_without_batch(db, artifact_id, reviewer_id).woken)
    return pending, woken, undelivered


def waiting_comments(db, reviewer_id: str, artifact_id: str) -> dict[str, dict[str, bool]]:
    """The comments in each batch a send would take, and whether its recipient has stopped that thread.

    Read before the send, since delivering a tagged reply puts its recipient back on the thread. A batch of
    edits alone has none.
    """
    batches: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in db.execute(
        """SELECT b.id AS batch_id,b.recipient_id,c.id,c.parent_id,i.event FROM doc_feedback_batches b
             LEFT JOIN doc_feedback_batch_items i ON i.batch_id=b.id LEFT JOIN doc_comments c ON c.id=i.comment_id
            WHERE b.state IN ('open','undelivered') AND b.author_kind='agent' AND b.author_id=? AND b.artifact_id=?""",
        (reviewer_id, artifact_id),
    ):
        batches[row["batch_id"], row["recipient_id"]].extend([{**dict(row), "kind": "comment"}] if row["id"] else [])
    waiting = {}
    for (batch_id, recipient_id), items in batches.items():
        kept = comment_recipients.filter_stopped_replies(db, items, recipient_id, person_owner=False)
        waiting[batch_id] = {item["id"]: item not in kept for item in items}
    return waiting


def held_back(db, reviewer_id: str, waiting: dict[str, dict[str, bool]]) -> tuple[bool, list[str]]:
    """Whether a send delivered anything `waiting_comments` read, and what it dropped: one sentence per reason.

    Delivery takes a comment it won't deliver out of its batch and keeps the ones it delivered.
    """
    after = db.execute(
        """SELECT b.id,b.recipient_id,b.delivery_outcome,
                  (SELECT json_group_array(i.comment_id) FROM doc_feedback_batch_items i WHERE i.batch_id=b.id) AS kept
             FROM doc_feedback_batches b WHERE b.id IN (SELECT value FROM json_each(?)) ORDER BY b.opened_at,b.id""",
        (json.dumps(list(waiting)),),
    ).fetchall()
    sender = db.execute("SELECT id,local_only,project_id FROM threads WHERE id=?", (reviewer_id,)).fetchone()
    by_reason: dict[str, list[str]] = defaultdict(list)
    for batch in after:
        for comment_id in sorted(waiting[batch["id"]].keys() - set(json.loads(batch["kept"]))):
            stopped = waiting[batch["id"]][comment_id]
            by_reason[_drop_reason(db, comment_id, batch["recipient_id"], sender, stopped)].append(comment_id)
    delivered = any(batch["delivery_outcome"] in ("node", "ui") for batch in after)
    return delivered, [f"Comment{'s' if len(ids) > 1 else ''} {', '.join(ids)}: {reason}" for reason, ids in by_reason.items()]


def _drop_reason(db, comment_id: str, recipient_id: str, sender, stopped: bool) -> str:
    """In delivery's order: a stopped thread's reply is dropped before its Local only setting is checked."""
    if not stopped:
        refusal = comment_recipients.locality_disposition(db, {"id": comment_id}, recipient_id, sender, emit=False)
        if refusal:
            return refusal
    recipient = db.execute("SELECT title FROM threads WHERE id=?", (recipient_id,)).fetchone()
    name = (recipient["title"] if recipient else None) or recipient_id
    return f"{name} has left or acknowledged that comment thread, so the reply wasn't delivered."


def submit_fork_feedback(db, request_id: str, reviewer_thread_id: str,
                         artifact_id: str) -> tuple[bool, list[str], list[dict]]:
    """Check the fork's ownership, then use the reviewer's ordinary send."""
    request = db.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
    if request is None or request["reviewer_thread_id"] != reviewer_thread_id:
        raise PermissionError("review fork no longer owns this request")
    if request["artifact_id"] != artifact_id or request["state"] == "withdrawn":
        raise ValueError("review request is no longer open")
    if request["state"] == "submitted":
        return False, [], []
    admit_feedback(db, request_id, author_kind="agent", author_id=reviewer_thread_id, artifact_id=artifact_id)
    pending, woken, undelivered = send_document_feedback(db, reviewer_thread_id, artifact_id)
    woken.extend(submit_without_batch(db, artifact_id, reviewer_thread_id, fork_end=True).woken)
    return pending, woken, undelivered
