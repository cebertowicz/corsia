"""Shared validation and decisions for anchored document comments and suggestions.

Every adapter (the user routes, the native agent tools, and the agent route the
``corsia doc`` CLI calls) goes through this module, so the create rules, the
stale check, the decider check and the decision write each live once. Accepting
writes the document through a writer the adapter injects, because the validated
document save lives in the API layer, which this module does not import.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Protocol
from weakref import WeakValueDictionary

from doceditor import comments as store, feedback_suggestion_decisions, suggestion_history
from doceditor.comment_action_errors import CommentActionError, UnrecordedKept
from doceditor.comment_validation import validate_create as validate_create
from doceditor.doc_text import read_suggestion_text
from doceditor.quote_anchor import _cp_at_u16, reanchor
from doceditor.comment_permissions import check_agent_update as check_agent_update, check_decider, owner_row
from doceditor.unrecorded_accept import (
    UNDO_ACCEPTED_MESSAGE, UNRECORDED_MESSAGE, undo_factory,
)
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_off_db
from infra.failure_reference import new_error_reference
from registry import models as registry_models

log = logging.getLogger(__name__)

DECISIONS = {"accept": "accepted", "reject": "rejected"}
SUGGESTION_REASON_MAX_CHARS = 2_000

STALE_MESSAGE = (
    "The text this suggestion replaces is no longer in the document, so it cannot be applied. "
    "Reject it, or ask its author to suggest again against the current text."
)

INSERT_STALE_MESSAGE = (
    "The text this suggestion follows is no longer in the document, so it cannot be applied. "
    "Reject it, or ask its author to suggest again against the current text."
)

# Suggestions whose edit is in the document and whose acceptance is not saved yet. The two document writers add
# an id as its bytes land; saving the acceptance removes it, and so does putting the text back after a failed
# acceptance. One left here had its accept fail in between and could not be put back.
# The quote an insertion follows is still there, so only this keeps a second Accept from inserting the text again,
# after a reject and re-open too. Kept in this server process, as the lock below is.
landed_accepts: set[str] = set()
# The error reference each one left there was logged with, so a second Accept can say it again.
landed_references: dict[str, str] = {}

# Writes ``text`` to the document at ``path`` in scope ``project_id``, recording ``reason`` and the
# accepted suggestion ids (the last argument) where the save keeps history; raises when refused.
# It adds those ids to ``landed_accepts`` as the bytes land. A put-back write passes
# ``suppress_feedback`` so it leaves no edit feedback and tells no author anything.
class DocumentWriter(Protocol):
    def __call__(
        self, path: str, text: str, project_id: str | None, reason: str, expected_sha256: str | None,
        suggestion_author: str | None, accepted: tuple[str, ...], /, *, suppress_feedback: bool = False,
    ) -> Awaitable[dict[str, Any] | None]: ...

_accept_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def accept_lock(artifact_id: str) -> asyncio.Lock:
    """Serialize one document's suggestion decisions from loading through recording.

    An insertion's place depends on its accepted siblings, so the next Accept must read every earlier
    one's recorded decision. Callers hold a strong reference while waiting or working, so an idle
    document leaves no lock behind. The lock lives in this server process.
    """
    lock = _accept_locks.get(artifact_id)
    if lock is None:
        lock = _accept_locks[artifact_id] = asyncio.Lock()
    return lock


@asynccontextmanager
async def accepting(
    comment_ids: Sequence[str], undone_message: str,
    *, undo: Callable[[list[str]], Awaitable[bool]] | None = None,
) -> AsyncIterator[None]:
    """Say what happened when an accept fails after its edit reached the document, wherever between the two writes.

    The text from just before the accept goes back first (``undo`` returns whether the document reads
    back holding it, the way an undone acceptance is put back). When it did, the ids leave
    ``landed_accepts`` and the caller gets the ordinary retry error. Anything else that failed after
    the text landed — whatever the error is — leaves the text in the document and raises
    ``UnrecordedKept``: a second Accept is refused with ``UNRECORDED_MESSAGE``, and the reference
    ties the message to its log line, which carries the cause.
    """
    earlier = landed_accepts.intersection(comment_ids)
    try:
        yield
    except Exception as exc:
        landed = sorted(landed_accepts.intersection(comment_ids) - earlier)
        if not landed:
            raise
        if undo is not None and await undo(landed):
            landed_accepts.difference_update(landed)
            log.warning("Suggestions %s were put back after their acceptance was not recorded",
                        landed, exc_info=True)
            raise CommentActionError("unrecorded", undone_message) from exc
        reference = new_error_reference()
        landed_references.update(dict.fromkeys(landed, reference))
        log.warning("Suggestions %s are in the document but their acceptance was not recorded "
                    "(reference %s)", landed, reference, exc_info=True)
        raise UnrecordedKept(UNRECORDED_MESSAGE, reference=reference, landed=tuple(landed)) from exc


def suggestion_span(comment: dict[str, Any], document_text: str) -> tuple[int, int]:
    """Resolve one suggestion's code-point span, or refuse it as stale or as already in the document."""
    if comment.get("replacement") is None:
        raise CommentActionError("not_suggestion", "This comment is not a suggestion.")
    if comment["id"] in landed_accepts:
        # The same state, words and reference as the first failure that could not be put back; for an
        # accept, ``unrecorded`` means only "put back, try again".
        raise UnrecordedKept(UNRECORDED_MESSAGE, reference=landed_references.get(comment["id"]),
                             landed=(comment["id"],))
    span = reanchor(
        document_text, comment["anchor_text"], from16=comment.get("from_off"),
        to16=comment.get("to_off"), prefix=comment.get("anchor_prefix"),
        suffix=comment.get("anchor_suffix"),
    )
    stale_message = INSERT_STALE_MESSAGE if comment.get("insert_after") else STALE_MESSAGE
    if span is None:
        raise CommentActionError("stale", stale_message)
    start, end = _cp_at_u16(document_text, span[0]), _cp_at_u16(document_text, span[1])
    if start is None or end is None or document_text[start:end] != comment["anchor_text"]:
        raise CommentActionError("stale", stale_message)
    return start, end


def suggestion_edit_span(comment: dict[str, Any], span: tuple[int, int]) -> tuple[int, int]:
    """Map a resolved quoted span to the text the suggestion changes."""
    return (span[1], span[1]) if comment.get("insert_after") else span


def insertion_position(comment: dict[str, Any], document_text: str, point: int) -> int:
    """Skip accepted older insertions still contiguous after the same quote."""
    key = (comment.get("created_at", ""), comment["id"])
    anchor_end = point
    for sibling in sorted(comment["_accepted_insertions"], key=lambda row: (row.get("created_at", ""), row["id"])):
        if (sibling.get("created_at", ""), sibling["id"]) >= key:
            break
        if sibling.get("anchor_text") != comment.get("anchor_text"):
            continue
        try:
            sibling_span = suggestion_span(sibling, document_text)
        except CommentActionError:
            continue
        if sibling_span[1] != anchor_end:
            continue
        replacement = sibling["replacement"]
        if not document_text.startswith(replacement, point):
            break
        point += len(replacement)
    return point


def splice_suggestion(document_text: str, comment: dict[str, Any], span: tuple[int, int]) -> str:
    """Apply a previously resolved suggestion span to ``document_text``."""
    start, end = span
    return document_text[:start] + comment["replacement"] + document_text[end:]


def applied_text(comment: dict[str, Any], document_text: str) -> str:
    """Return ``document_text`` with one re-anchored suggestion applied."""
    start, end = suggestion_edit_span(comment, suggestion_span(comment, document_text))
    if comment.get("insert_after"):
        start = end = insertion_position(comment, document_text, start)
    return splice_suggestion(document_text, comment, (start, end))


def _record_decision_row(
    connection, comment_id: str, *, decision: str, decided_by: str,
    decided_by_thread_id: str | None, decision_event_id: str, decided_at: str, bulk: bool = False,
) -> dict[str, Any]:
    # A suggestion that already has replies stays open after it is decided, so the discussion can go on.
    replied = connection.execute("SELECT 1 FROM doc_comments WHERE parent_id=? LIMIT 1", (comment_id,)).fetchone() is not None
    row = store.update(comment_id, {
        "decision": DECISIONS[decision],
        "decided_by": decided_by,
        "decided_by_thread_id": decided_by_thread_id,
        "decided_at": decided_at,
        "decision_event_id": decision_event_id,
        "decided_in_bulk": bulk,
        "resolved": not replied,
        "closed_by_decision": not replied,
    }, db=connection)
    if row is None:
        raise CommentActionError("not_found", "Comment not found")
    if decided_by_thread_id:
        from doceditor import feedback_answered, writer_line
        from doceditor.comment_recipients import reset_action
        reset_action(connection, row, decided_by_thread_id)
        feedback_answered.mark_thread(connection, comment_id, decided_by_thread_id)
        # A decision made holding the thread's writer turn settles the agent's saved row in this write.
        writer_line.landed(connection, str(row.get("parent_id") or row["id"]), decided_by_thread_id)
    return row


def validate_decision_reason(reason: str | None) -> str | None:
    """Keep a verbatim optional decision reason within every adapter's bound."""
    if reason is not None and len(reason) > SUGGESTION_REASON_MAX_CHARS:
        raise CommentActionError(
            "reason_too_long",
            f"reason must be at most {SUGGESTION_REASON_MAX_CHARS} characters",
        )
    return reason


def record_decision(
    comment_id: str, *, decision: str, decided_by: str,
    decided_by_thread_id: str | None, reason: str | None = None, db=None,
    hashes: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Record one decision and return the decided row."""
    reason = validate_decision_reason(reason)
    decided_at = datetime.now(timezone.utc).isoformat()
    decision_event_id = uuid.uuid4().hex
    with write_transaction(db, scope="record_doc_suggestion_decision") as connection:
        row = _record_decision_row(
            connection, comment_id, decision=decision, decided_by=decided_by,
            decided_by_thread_id=decided_by_thread_id, decision_event_id=decision_event_id,
            decided_at=decided_at,
        )
        if hashes is not None:
            suggestion_history.record_history(connection, decision_event_id, row["artifact_id"], [row], *hashes)
        feedback_suggestion_decisions.record_suggestion_decisions(
            connection, [row], decision=DECISIONS[decision], decided_by=decided_by,
            decided_by_thread_id=decided_by_thread_id, decision_event_id=decision_event_id,
            reason=reason,
        )
        return row


def check_user_text_edit(comment: dict[str, Any], fields: dict[str, Any]) -> None:
    """Refuse a user's edit to the text of a comment someone else wrote.

    The user may still reply to, resolve, re-open or re-anchor any comment
    (DCOL-FR10.3).
    """
    if "body" in fields and comment.get("author_kind") != "user":
        raise CommentActionError(
            "not_author",
            "Only the author can change a comment's text. Reply to it instead.",
        )


def reopen_fields(comment: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Apply the re-open rule to a comment patch.

    The two ways a decided suggestion re-opens:

    - Re-open (this patch): re-opening a rejected suggestion clears its decision. An
      accepted one cannot re-open, because its edit is already in the text.
    - Reply (``comments.create_with_status``): the first reply to a suggestion its
      decision closed re-opens it and keeps the decision (``comment_closure.closed_by_decision``). A
      thread a person resolved stays resolved whatever replies follow, as for any comment.
    """
    if fields.get("resolved") is True:
        if comment.get("replacement") is not None and not comment.get("decision"):
            raise CommentActionError(
                "suggestion_decision_required",
                "Accept or reject this suggestion instead of resolving it.",
            )
    if fields.get("resolved") is not False or not comment.get("decision"):
        return fields
    if comment["decision"] == DECISIONS["accept"]:
        raise CommentActionError(
            "reopen_accepted",
            "This suggestion was accepted, so its edit is already in the document and it cannot "
            "be re-opened. Suggest again to change the text.",
        )
    return {**fields, "decision": None, "decided_by": None,
            "decided_by_thread_id": None, "decided_at": None, "decision_event_id": None,
            "decided_in_bulk": None}


async def decide_suggestion(
    comment_id: str, decision: str, *, user_id: str, decided_by: str,
    actor_thread_id: str | None, write: DocumentWriter, include_document: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    """Accept or reject one suggestion; the single path every adapter calls.

    Accept writes the applied text through ``write`` first and records the
    decision only after the write succeeds. If recording then fails, the error
    says the edit was applied, never success.
    """
    if decision not in DECISIONS:
        raise CommentActionError("decision", "decision must be accept or reject")
    reason = validate_decision_reason(reason)
    artifact_id = await run_in_db(store.get_artifact_id_for_comment, comment_id)
    if artifact_id is None:
        raise CommentActionError("not_found", "Comment not found")
    async with accept_lock(artifact_id):
        return await _decide_suggestion(
            comment_id, decision, user_id=user_id, decided_by=decided_by, actor_thread_id=actor_thread_id,
            write=write, include_document=include_document, reason=reason)


async def _land_single_accept(
    comment: dict[str, Any], artifact: dict[str, Any], project_id: str | None,
    actor_thread_id: str | None, user_id: str, write: DocumentWriter, undo_state: dict[str, str],
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """Apply one suggestion's accept, through the live lane or as a plain write, and record in
    ``undo_state`` the text just before it and the hash of what it left, so a failed acceptance can
    be put back. Returns the live receipt and the history hashes, one of them always None."""
    from doceditor.live_suggestions import accept_live
    receipt = await accept_live(
        artifact, project_id, [comment], actor_thread_id, user_id=user_id, single=True)
    if receipt is not None:
        undo_state["before"] = receipt["before_text"]
        undo_state["after"] = hashlib.sha256(receipt["text"].encode("utf-8")).hexdigest()
        return receipt, None
    document_text = await run_off_db(read_suggestion_text, artifact["path"])
    updated_text = applied_text(comment, document_text)
    before, after = (hashlib.sha256(text.encode()).hexdigest() for text in (document_text, updated_text))
    undo_state["before"], undo_state["after"] = document_text, after
    await write(
        artifact["path"], updated_text, project_id,
        f"Accepted suggestion {comment['id']} from {comment['author']}", before,
        str(comment["author"]) if comment["author_kind"] == "user" else None, (comment["id"],),
    )
    return None, (before, after)


async def _decide_suggestion(
    comment_id: str, decision: str, *, user_id: str, decided_by: str,
    actor_thread_id: str | None, write: DocumentWriter, include_document: bool, reason: str | None,
) -> dict[str, Any]:
    """An Accept runs this whole body under its document's ``accept_lock``."""

    def _load():
        db = get_db()
        try:
            comment = store.get_comment(comment_id, db=db)
            artifact = registry_models.get_artifact(comment["artifact_id"], db=db) if comment else None
            if comment is None or artifact is None:
                raise CommentActionError("not_found", "Comment not found")
            owner = owner_row(db, artifact["parent_thread_id"])
            check_decider(user_id=user_id, actor_thread_id=actor_thread_id, artifact=artifact, db=db,
                          comment=comment, decision=decision)
            if decision == "accept" and comment.get("insert_after"):
                comment["_accepted_insertions"] = store.accepted_insertions(
                    comment["artifact_id"], [comment["anchor_text"]], db=db)[comment["anchor_text"]]
            return comment, artifact, owner[1] if owner else None
        finally:
            db.close()

    comment, artifact, project_id = await run_in_db(_load)
    if comment.get("replacement") is None:
        raise CommentActionError("not_suggestion", "This comment is not a suggestion.")
    if comment.get("decision"):
        raise CommentActionError(
            "decided",
            f"This suggestion was already {comment['decision']}. Re-open a rejected suggestion "
            "before deciding it again.",
        )
    live_receipt = None
    hashes = None
    # The text just before the accept and the hash of what it left, filled as the accept writes, so a
    # failed acceptance can be put back. Empty when the accept never got as far as writing.
    undo_state: dict[str, str] = {}
    undo = undo_factory(artifact, project_id, user_id, actor_thread_id, write, undo_state, only=comment_id)

    def _record():
        db = get_db()
        try:
            row = record_decision(
                comment_id, decision=decision, decided_by=decided_by,
                decided_by_thread_id=actor_thread_id, reason=reason, db=db, hashes=hashes,
            )
        finally:
            db.close()
        if decision == "accept":
            landed_accepts.discard(comment_id)
        return row

    async with accepting([comment_id], UNDO_ACCEPTED_MESSAGE, undo=undo):
        if decision == "accept":
            live_receipt, hashes = await _land_single_accept(
                comment, artifact, project_id, actor_thread_id, user_id, write, undo_state)
        row = await run_in_db(_record)
    if live_receipt is not None and include_document:
        row["_live_receipt"] = live_receipt
    return row
