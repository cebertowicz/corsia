"""Shared validation and decisions for anchored document comments and suggestions.

Every adapter (the user routes, the native agent tools, and the agent route the
``corsia doc`` CLI calls) goes through this module, so the create rules, the
stale check, the decider check and the decision write each live once. Accepting
writes the document through a writer the adapter injects, because the validated
document save lives in the API layer, which this module does not import.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from weakref import WeakValueDictionary

from doceditor import accept_writes, comments as store, feedback_suggestion_decisions, suggestion_history
from doceditor.feedback_batch_core import utc_now
from doceditor.comment_action_errors import CommentActionError
from doceditor.comment_validation import validate_create as validate_create
from doceditor.doc_text import read_suggestion_text
from doceditor.quote_anchor import _cp_at_u16, reanchor, replacement_stands
from doceditor.comment_permissions import check_agent_update as check_agent_update, check_decider, owner_row
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_off_db
from registry import models as registry_models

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

# Writes ``text`` to the document at ``path`` in scope ``project_id``, recording ``reason`` and the
# accepted suggestion ids (the last argument) where the save keeps history; raises when refused.
DocumentWriter = Callable[
    [str, str, str | None, str, str | None, str | None, tuple[str, ...]], Awaitable[dict[str, Any] | None]
]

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


def suggestion_span(comment: dict[str, Any], document_text: str) -> tuple[int, int]:
    """Resolve one suggestion's code-point span, or refuse it as stale."""
    if comment.get("replacement") is None:
        raise CommentActionError("not_suggestion", "This comment is not a suggestion.")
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
            if not sibling.get("decision"):
                continue  # Its accept stopped before the text was written.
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


def already_applied(comment: dict[str, Any], document_text: str) -> bool:
    """Whether an earlier accept put this suggestion's text in the document without its decision being saved.

    Its receipt says so by the document's hash. Once the document changed since, the suggested text still standing at
    its place says so. When it isn't there, the accept stopped before writing it or someone took it out since, so it
    is applied as any suggestion is, or refused when its quoted text is gone.
    """
    receipt = comment.get("_unfinished_accept")
    if not receipt:
        return False
    current = accept_writes.text_hash(document_text)
    if current == receipt["before"]:
        return False
    if current == receipt["after"]:
        return True
    if comment.get("insert_after"):
        point = insertion_position(comment, document_text, suggestion_span(comment, document_text)[1])
        return document_text.startswith(comment["replacement"], point)
    return replacement_stands(comment, document_text)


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
    accept: suggestion_history.Accept | None = None,
) -> dict[str, Any]:
    """Record one decision and return the decided row. ``accept`` names the receipts this decision settles."""
    reason = validate_decision_reason(reason)
    decided_at = utc_now()
    decision_event_id = accept.event_id if accept else uuid.uuid4().hex
    with write_transaction(db, scope="record_doc_suggestion_decision") as connection:
        row = _record_decision_row(
            connection, comment_id, decision=decision, decided_by=decided_by,
            decided_by_thread_id=decided_by_thread_id,
            decision_event_id=accept.event_of(comment_id) if accept else decision_event_id, decided_at=decided_at,
        )
        if accept is not None:
            suggestion_history.settle_accept(connection, accept, [row])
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
      accepted one cannot re-open, because its edit is already in the text. Its event id stays:
      it may name an accept that stopped with the text in (``suggestion_history``).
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
            "decided_by_thread_id": None, "decided_at": None,
            "decided_in_bulk": None}


async def decide_suggestion(
    comment_id: str, decision: str, *, user_id: str, decided_by: str,
    actor_thread_id: str | None, write: DocumentWriter, include_document: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    """Accept or reject one suggestion; the single path every adapter calls.

    Accept stores its receipt, writes the applied text, then records the decision (``accept_writes``). When
    an earlier accept already put the text in, only the decision is recorded.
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
            suggestion_history.attach_unfinished(db, [comment])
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
    event_id = document = None
    if decision == "accept":
        from doceditor.live_suggestions import accept_live
        document = await accept_live(artifact, project_id, [comment], actor_thread_id, user_id=user_id, single=True)
        if document is not None:
            event_id = document["event_id"]
        else:
            text = await run_off_db(read_suggestion_text, artifact["path"])
            if already_applied(comment, text):
                document = {"text": text, "revision": accept_writes.text_hash(text), "server_saved": True}
            else:
                event_id, _ = await accept_writes.write_file(
                    artifact, [comment], text, applied_text(comment, text),
                    lambda after, before_sha256: write(
                        artifact["path"], after, project_id, f"Accepted suggestion {comment_id} from {comment['author']}",
                        before_sha256, str(comment["author"]) if comment["author_kind"] == "user" else None, (comment_id,)),
                    several=False)
    accept = (accept_writes.settling([comment], [comment_id], event_id, undoable=document is None)
              if decision == "accept" else accept_writes.rejecting([comment]))

    def _record():
        db = get_db()
        try:
            return record_decision(
                comment_id, decision=decision, decided_by=decided_by,
                decided_by_thread_id=actor_thread_id, reason=reason, db=db, accept=accept,
            )
        finally:
            db.close()

    if decision == "reject":
        return await run_in_db(_record)
    with accept_writes.refused_when_unsaved("unrecorded", [comment_id], several=False):
        row = await run_in_db(_record)
    if include_document:
        if document is not None:
            row["_document"] = document
        if accept.earlier:
            row["decision_event_id"] = None  # No receipt holds the text before this accept, so there is no undo.
    return row
