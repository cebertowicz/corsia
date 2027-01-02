"""Close a delivered feedback task when the person has settled every item it holds.

The owner's task for another agent's batch asks for judgment on each item. A
suggestion the person accepted or rejected, or a comment resolved, has had it,
so the last such item settles the task with the outcomes as its evidence.
Acknowledged or replied-to comments are still owed judgment and never count,
and a batch that carried an edit item is never settled here. A batch can join
an earlier batch's task (``plans.feedback_join``), so a task settles only once
every batch delivered into it is settled. Only a task whose batches are all an
agent's settles here: the person resolves their own comments, so a task holding
any person's batch is not closed here, whichever kind of batch joined it first.
Its owner closes it, or a side run's clean end that left nothing on it owed
(``doceditor.page_claims.release_side_run``).

A task is the page's one task, so a review can sit in it beside comments
(``plans.feedback_join``). ``holds_other_open_input`` is the one answer to
"does this task still hold anything open besides what is finishing now"; review
submit, review cancel and the settlement here each ask it in the same write
transaction as their change to the task, so whichever input finishes last
accepts the task, exactly once.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def _outcome(item) -> str | None:
    """How one comment item was settled, or None while its judgment is still owed."""
    if item["decision"]:
        return f"suggestion {item['decision']} by {item['decided_by']}"
    return "resolved" if item["resolved"] else None


def _batch_evidence(db, batch) -> list[str] | None:
    """One evidence line per item of a settled batch, or None while any is still owed."""
    items = db.execute(
        """SELECT c.id,c.resolved,c.decision,c.decided_by FROM doc_feedback_batch_items i
           JOIN doc_comments c ON c.id=i.comment_id WHERE i.batch_id=? ORDER BY c.created_at,c.id""",
        (batch["id"],),
    ).fetchall()
    # The batch's count includes its edit item, which delivery has already cleared.
    outcomes = [_outcome(item) for item in items]
    if batch["item_count"] != len(items) or None in outcomes:
        return None
    return [f"Comment {item['id']}: {outcome}" for item, outcome in zip(items, outcomes)]


_OPEN_REVIEW_STATES = ("forked", "handed_back", "failed")


def holds_other_open_input(db, node_id: str, *, request_id: str | None = None,
                           batch_ids: tuple[str, ...] = ()) -> bool:
    """Whether the task holds an open review other than ``request_id`` or an unsettled batch outside ``batch_ids``.

    Read per input: each review request by its own state, each batch by its own
    items. A batch of the person's, or one carrying an edit, stays open until the
    owner closes the task, the same as everywhere in this module.
    """
    if open_review(db, node_id, request_id=request_id):
        return True
    rows = db.execute(
        "SELECT id,item_count,author_kind FROM doc_feedback_batches WHERE delivered_node_id=? ORDER BY created_at,id",
        (node_id,),
    ).fetchall()
    return any(
        row["author_kind"] != "agent" or _batch_evidence(db, row) is None
        for row in rows if row["id"] not in batch_ids
    )


def open_review(db, node_id: str, *, request_id: str | None = None) -> bool:
    """Whether the task holds an open review other than ``request_id``: running, waiting for a run, or failed."""
    marks = ",".join("?" for _ in _OPEN_REVIEW_STATES)
    return db.execute(
        f"SELECT 1 FROM doc_review_requests WHERE node_id=? AND id IS NOT ? AND state IN ({marks}) LIMIT 1",
        (node_id, request_id, *_OPEN_REVIEW_STATES),
    ).fetchone() is not None


def settle_batches_of(db, comment_id: str) -> None:
    """Settle each feedback task holding ``comment_id`` whose batches are all an agent's and now all settled."""
    from plans import public

    tasks = db.execute(
        """SELECT DISTINCT b.recipient_id,b.delivered_node_id FROM doc_feedback_batches b
           JOIN doc_feedback_batch_items i ON i.batch_id=b.id
           WHERE i.comment_id=? AND b.author_kind='agent' AND b.delivered_node_id IS NOT NULL""",
        (comment_id,),
    ).fetchall()
    for task in tasks:
        batches = db.execute(
            """SELECT id,item_count,author_kind FROM doc_feedback_batches
               WHERE delivered_node_id=? AND recipient_id=? ORDER BY created_at,id""",
            (task["delivered_node_id"], task["recipient_id"]),
        ).fetchall()
        if not all(batch["author_kind"] == "agent" for batch in batches):
            continue
        evidence = [_batch_evidence(db, batch) for batch in batches]
        if None in evidence:
            continue
        if holds_other_open_input(db, task["delivered_node_id"], batch_ids=tuple(batch["id"] for batch in batches)):
            # A review still open on the page's task settles it when it is submitted.
            continue
        lines = "\n".join(line for batch_lines in evidence if batch_lines for line in batch_lines)
        try:
            public.settle_feedback_node(db, task["recipient_id"], batches[0]["id"], evidence=lines)
        except public.PlanError as exc:
            # The person's decision stands; the owner closes a task that cannot settle itself.
            log.warning("feedback task %s not settled: %s", task["delivered_node_id"], exc)
