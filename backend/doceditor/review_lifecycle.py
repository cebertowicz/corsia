"""One writer for a document review request's lifecycle."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from infra.write_effects import after_commit

FALLBACK_STATES = frozenset({"handed_back", "failed"})

# The one definition of a request's comments, for every reader: the reviewer's
# comments on its document from the request's start to its end. Requires a
# request `r` and a comment `c` in the query.
REQUEST_COMMENTS = (
    "c.artifact_id=r.artifact_id AND c.author_kind='agent' AND c.author_thread_id=r.reviewer_thread_id "
    "AND c.created_at>=r.created_at "
    "AND (r.state NOT IN ('submitted','withdrawn') OR c.created_at<=r.state_changed_at)"
)


@dataclass(frozen=True)
class ReviewTransition:
    changed: bool = False
    woken: tuple[str, ...] = ()


def transition(db, request_id: str, state: str, *, reason: str | None = None) -> ReviewTransition:
    """Change only the request; terminal states win races in the write transaction.

    Where a request leaves its running state (``forked``), its review copy's end note is written under
    the one rule (``side_run_notes``): the fork's start note is in the journal and main didn't hear the
    end live. A review whose fork never launched has no start note, so it leaves no end note either.
    """
    from infra.product_events import emit_product_event

    if state not in {"forked", "submitted", "withdrawn", *FALLBACK_STATES}:
        raise ValueError(f"unknown review state: {state}")
    if state in FALLBACK_STATES and not reason:
        raise ValueError("a review hand-back requires a reason")
    prior = db.execute(
        "SELECT state, state_changed_at, fork_id, reviewer_thread_id, artifact_id, node_id "
        "FROM doc_review_requests WHERE id=?",
        (request_id,),
    ).fetchone()
    source = "state='forked'" if state in FALLBACK_STATES else "state IN ('forked','handed_back','failed')"
    changed = db.execute(
        f"UPDATE doc_review_requests SET state=?,state_changed_at=?,reason=COALESCE(?,reason) "
        f"WHERE id=? AND {source}",
        (state, datetime.now(timezone.utc).isoformat(), reason, request_id),
    ).rowcount
    if not changed:
        return ReviewTransition()
    from doceditor.page_reviews import PAGE_TASK

    # A review routed to its reviewer's page task was never handed back, so it is no outcome.
    if state != "forked" and not (state == "handed_back" and reason == PAGE_TASK):
        after_commit(db, lambda: emit_product_event(
            "documents", f"review_{state}", properties={"request_id": request_id, "reason": reason},
        ))
    if prior is not None and prior["state"] == "forked" and state != "forked":
        _end_note(db, prior, reason=reason)
    return ReviewTransition(True)


def _end_note(db, prior, *, reason: str | None) -> None:
    """The review copy's end note where the request leaves its running state, under the one rule.

    Main hears a review's end live only through the page's progress note, and only on related work for
    the page task and not at an account usage limit, whose line is never told. A review copy's notes
    are keyed by the page: its artifact's id, with no page task in the key, since a review copy can
    exist without one. The start note is looked for since the copy launched, when the request became
    ``forked``: a request can wait on its page task long before that.
    """
    from doceditor import page_claims, side_run_notes
    from doceditor.page_reviews import USAGE_LIMIT
    from plans import public

    fork_id = prior["fork_id"]
    if not fork_id:
        return
    thread_id = str(prior["reviewer_thread_id"])
    node_id = prior["node_id"]
    told = (reason != USAGE_LIMIT and node_id is not None
            and page_claims.main_state(db, thread_id, str(node_id)) == page_claims.RELATED)
    side_run_notes.write_end_note(
        db, thread_id=thread_id, fork_id=str(fork_id), path=str(prior["artifact_id"]),
        page=public.artifact_name(db, str(prior["artifact_id"])), node_id=None, told=told,
        since=str(prior["state_changed_at"]),
    )


def review_state(db, row) -> Literal["open", "ended", "missing"]:
    """A fork is pending; a handed-back request follows its public Plans task."""
    if row["state"] == "forked":
        return "open"
    if row["state"] not in FALLBACK_STATES:
        return "ended"
    from plans import public

    try:
        return "open" if public.review_is_open(db, row["node_id"]) else "ended"
    except public.PlanError as exc:
        if str(exc).startswith("unknown plan node:"):
            return "missing"  # test_missing_continuation_node_is_closed_and_unwatched covers this Plans contract.
        raise


def is_open(db, row) -> bool:
    return review_state(db, row) == "open"


def notify_change(db, request, artifact) -> None:
    """Invalidate the request's affected readers after its transaction commits."""
    from plans import public
    from registry.change_notifications import build_artifact_change_messages

    affected = [request["reviewer_thread_id"], artifact["parent_thread_id"]]
    if request["requester_kind"] == "agent":
        affected.append(request["requester_id"])
    messages = build_artifact_change_messages(
        request["artifact_id"], owner_thread_id=artifact["parent_thread_id"],
        affected_thread_ids=affected, db=db,
    )
    after_commit(db, lambda: public.deliver_notifications(messages))


def admit_feedback(db, request_id: str, *, author_kind, author_id, artifact_id) -> None:
    """Refuse feedback unless this request still belongs to its reviewer."""
    request = db.execute(
        "SELECT * FROM doc_review_requests WHERE id=?", (request_id,),
    ).fetchone()
    if (request is None or request["state"] != "forked"
            or author_kind != "agent" or request["reviewer_thread_id"] != author_id
            or request["artifact_id"] != artifact_id):
        raise ValueError("review fork no longer owns this feedback")


def pending_request(db, artifact_id: str, reviewer_id: str):
    """Only the latest request can be answered, while its fork or task is open."""
    row = db.execute(
        "SELECT * FROM doc_review_requests WHERE artifact_id=? AND reviewer_thread_id=? "
        "ORDER BY created_at DESC,id DESC LIMIT 1", (artifact_id, reviewer_id),
    ).fetchone()
    return row if row is not None and is_open(db, row) else None


def _submit_request(db, row, batch_id: str | None) -> ReviewTransition:
    from doceditor.feedback_settlement import holds_other_open_input
    from infra.database import write_transaction
    from plans import public
    from registry import models

    result = transition(db, row["id"], "submitted")
    if not result.changed:
        return result
    woken: list[str] = []
    with public.collect_wake_recipients(db, woken):
        if row["node_id"] is not None:
            with write_transaction(db, scope="settle_review_task") as connection:
                evidence = (
                    f"Document review comments delivered to the owner in batch {batch_id}."
                    if batch_id else "Document review submitted to the owner."
                )
                # The page's one task may hold others' comments too; this review then
                # ends alone, and the requester hears below either way.
                public.settle_review_node(
                    connection, row["node_id"], evidence=evidence, provenance="document.review_request",
                    others_open=holds_other_open_input(connection, row["node_id"], request_id=row["id"]),
                )
        if row["state"] == "forked" and row["fork_id"]:
            from doceditor import page_claims

            # A review fork's clean end lets go of its page through the side runs' release, with
            # its last read.
            page_claims.release_side_run(db, str(row["fork_id"]), note=None, writes=0)
    artifact = models.get_artifact(row["artifact_id"], db=db)
    if artifact is not None:
        notify_change(db, row, artifact)
    if row["state"] == "forked":
        _receipt(db, row)
    return ReviewTransition(True, tuple(woken))


def request_comment_counts(db, rows) -> dict[str, int]:
    """Each request's reviewer comments since it began; a submitted or withdrawn request stops counting at its end."""
    ids = [row["id"] for row in rows]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    found = db.execute(
        f"SELECT r.id, COUNT(c.id) FROM doc_review_requests r LEFT JOIN doc_comments c ON {REQUEST_COMMENTS} "
        f"WHERE r.id IN ({marks}) GROUP BY r.id", ids,
    ).fetchall()
    return {row[0]: row[1] for row in found}


def request_comment_count(db, row) -> int:
    return request_comment_counts(db, [row])[row["id"]]


@dataclass(frozen=True)
class RequestDelivery:
    delivered_ids: tuple[str, ...] = ()
    undelivered: bool = False


def request_delivery(db, row) -> RequestDelivery:
    """What happened to the request's comments: the reviewer's batches holding any of them."""
    batches = db.execute(
        "SELECT b.id,b.state FROM doc_feedback_batches b JOIN doc_review_requests r ON r.id=? "
        "WHERE b.author_kind='agent' AND b.author_id=r.reviewer_thread_id AND b.artifact_id=r.artifact_id "
        "AND b.state IN ('delivered','undelivered') AND EXISTS ("
        "SELECT 1 FROM doc_feedback_batch_items i JOIN doc_comments c ON c.id=i.comment_id "
        f"WHERE i.batch_id=b.id AND {REQUEST_COMMENTS}) ORDER BY b.updated_at,b.id",
        (row["id"],),
    ).fetchall()
    return RequestDelivery(
        tuple(batch["id"] for batch in batches if batch["state"] == "delivered"),
        any(batch["state"] == "undelivered" for batch in batches),
    )


def _receipt(db, row) -> None:
    from infra.passive_changes import append_thread_context_note

    count = request_comment_count(db, row)
    delivery = request_delivery(db, row)
    summary = "nothing was sent to the document owner"
    if delivery.delivered_ids:
        marks = ",".join("?" for _ in delivery.delivered_ids)
        comments = db.execute(
            "SELECT c.body FROM doc_feedback_batch_items i JOIN doc_comments c ON c.id=i.comment_id "
            f"JOIN doc_review_requests r ON r.id=? WHERE i.batch_id IN ({marks}) AND {REQUEST_COMMENTS} "
            "ORDER BY c.created_at,c.id LIMIT 3", (row["id"], *delivery.delivered_ids),
        ).fetchall()
        summary = f"{count} review comments written; feedback was delivered"
        if comments:
            summary += ": " + "; ".join(str(comment["body"])[:200] for comment in comments)
    elif delivery.undelivered:
        summary = f"{count} review comments written; delivery failed and will be retried"
    append_thread_context_note(
        db, thread_id=row["reviewer_thread_id"],
        summary=f"Document review submitted for {row['artifact_id']}: {summary}",
        details={"kind": "artifact_review_receipt", "request_id": row["id"],
                 "artifact_id": row["artifact_id"], "item_count": count},
    )


def submit_without_batch(
    db, artifact_id: str, reviewer_id: str, batch_id: str | None = None, *, fork_end: bool = False,
) -> ReviewTransition:
    """Finish a continuation, or a fork that has reached its own end."""
    row = pending_request(db, artifact_id, reviewer_id)
    if row is not None and row["state"] == "forked" and not fork_end:
        return ReviewTransition()
    return _submit_request(db, row, batch_id) if row is not None else ReviewTransition()


# The reviewer's own finish: ``submit: true`` on a comment, or its turn ending. A comment
# reaches the owner at once, so an ordinary delivery never finishes a review.
FINISHING_CLOSES = frozenset({"submit", "turn_end"})


def settle_for_batch(db, batch) -> tuple[str, ...]:
    """Answer a pending request from feedback delivered to its owner when the reviewer finished it."""
    from registry import models

    if batch["author_kind"] != "agent":
        return ()
    delivered = db.execute(
        "SELECT state,delivery_outcome,closed_reason FROM doc_feedback_batches WHERE id=?", (batch["id"],),
    ).fetchone()
    if (delivered is None or delivered["state"] != "delivered"
            or delivered["delivery_outcome"] not in {"node", "ui"}
            or delivered["closed_reason"] not in FINISHING_CLOSES):
        return ()
    artifact = models.get_artifact(batch["artifact_id"], db=db)
    if artifact is None or batch["recipient_id"] != artifact["parent_thread_id"]:
        return ()
    row = pending_request(db, batch["artifact_id"], batch["author_id"])
    if row is None or row["state"] not in FALLBACK_STATES or not _continued(db, row, batch["id"]):
        return ()
    return _submit_request(db, row, batch["id"]).woken


def finish_at_turn_end(db, reviewer_id: str) -> tuple[str, ...]:
    """Submit the reviewer's continuation reviews whose feedback already reached the owner, as its turn ends.

    This is where a continuation's submit on an ordinary delivery moved. Comments go at once,
    so by turn end a review's batches are usually delivered and none is left for
    ``close_for_turn_end`` to close. Each review whose latest delivered batch from the reviewer holds
    feedback written after its hand-back is submitted with that batch, whatever else is still
    undelivered; with nothing delivered it stays open. A retry that delivers once the reviewer's
    turn has ended runs this same step (``feedback_batches.retry_batch``).
    """
    from registry import models

    woken: list[str] = []
    rows = db.execute(
        "SELECT * FROM doc_review_requests WHERE reviewer_thread_id=? AND state IN ('handed_back','failed') "
        "ORDER BY created_at,id", (reviewer_id,),
    ).fetchall()
    for row in rows:
        if not is_open(db, row):
            continue
        artifact = models.get_artifact(row["artifact_id"], db=db)
        if artifact is None:
            continue
        batches = db.execute(
            "SELECT id FROM doc_feedback_batches WHERE author_kind='agent' AND author_id=? AND artifact_id=? "
            "AND recipient_id=? AND state='delivered' AND delivery_outcome IN ('node','ui') "
            "ORDER BY updated_at DESC,id DESC", (reviewer_id, row["artifact_id"], artifact["parent_thread_id"]),
        ).fetchall()
        batch_id = next((batch["id"] for batch in batches if _continued(db, row, batch["id"])), None)
        if batch_id is not None:
            woken.extend(_submit_request(db, row, batch_id).woken)
    return tuple(woken)


def _continued(db, row, batch_id: str) -> bool:
    """A continuation is answered only by feedback written after its hand-back, never the fork's own."""
    return db.execute(
        "SELECT 1 FROM doc_feedback_batch_items i JOIN doc_comments c ON c.id=i.comment_id "
        f"JOIN doc_review_requests r ON r.id=? WHERE i.batch_id=? AND {REQUEST_COMMENTS} "
        "AND c.created_at>r.state_changed_at LIMIT 1", (row["id"], batch_id),
    ).fetchone() is not None
