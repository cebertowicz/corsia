"""What an agent's send left out: comments their batch dropped instead of delivering.

A comment refused as Local only, or a reply to someone who has left or acknowledged its thread,
leaves its batch for good when the batch is delivered. The batch then reads delivered, or empty when
nothing is left, so the sender's answer compares its items before and after the send.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Withheld:
    """Comments one recipient didn't get, and the sentences that tell their author so."""

    comment_ids: tuple[str, ...]
    text: str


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
            withheld.extend(_told(db, author_id, recipient_id, gone))
    return reached, withheld


def _told(db, author_id: str, recipient_id: str, comment_ids: tuple[str, ...]) -> list[Withheld]:
    from doceditor.comment_recipients import locality_disposition, taggable_agents
    from infra.local_only import send_held_reason

    row = db.execute("SELECT title FROM threads WHERE id=?", (recipient_id,)).fetchone()
    name = (row["title"] if row else None) or recipient_id
    sender = db.execute("SELECT id,user_id,local_only,project_id FROM threads WHERE id=?", (author_id,)).fetchone()
    # The delivery already counted this refusal; ask again without counting it twice.
    if locality_disposition(db, {}, recipient_id, sender, emit=False):
        several = len(comment_ids) > 1
        them = "them" if several else "it"
        return [Withheld(comment_ids, (
            f"Comment{'s' if several else ''} {', '.join(comment_ids)} to {name} {'were' if several else 'was'} not "
            f"delivered: {send_held_reason(name)}. Send {them} with delegate_send, which holds {them} for the "
            f"person's approval, or send {them} to a local agent."))]
    # Only an agent on the author's roster can be tagged; a worker, for one, is reached by a message.
    on_roster = any(agent["id"] == recipient_id
                    for agent in taggable_agents(db, user_id=sender["user_id"], thread_id=author_id))
    step = f'reply again with "{recipient_id}" in tagged_agent_ids' if on_roster else (
        f'send it to "{recipient_id}" with delegate_send')
    return [Withheld((comment_id,), (
        f"Comment {comment_id} to {name} was not delivered: {name} has {_stopped(db, comment_id, recipient_id)} that "
        f"comment thread. It stays on the thread, unread by {name}. If {name} needs to see it, {step}."))
        for comment_id in comment_ids]


def _stopped(db, comment_id: str, recipient_id: str) -> str:
    """Which of the two ends of a thread stopped its replies to this recipient."""
    left = db.execute(
        """SELECT 1 FROM doc_comments c JOIN doc_comment_recipient_state s
             ON s.root_id=COALESCE(c.parent_id,c.id) AND s.agent_id=? AND s.left_thread=1
            WHERE c.id=?""", (recipient_id, comment_id)).fetchone()
    return "left" if left else "acknowledged"
