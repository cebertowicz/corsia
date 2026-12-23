"""Canonical review-request service shared by the user, agent and CLI adapters."""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from core.agent_roster_queries import agent_rows
from doceditor import feedback_delivery, feedback_settlement
from doceditor.comments import validate_client_id
from doceditor.review_lifecycle import FALLBACK_STATES, is_open, notify_change, request_comment_count, request_comment_counts, review_state, transition
from infra.accounts import get_user
from infra.auth import is_owner_sentinel, may_access_artifact
from infra.corsia_agent import CorsiaAgentSettingError, get_corsia_agent
from infra.database import write_transaction
from infra.queries import get_thread_for_user
from infra.write_effects import after_commit
from plans import public
from prompts.artifact_review import continuation
from registry import models

OWNER_REFUSAL = "You own this document"
ROSTER_REFUSAL = "Reviewer {id} is not an active agent in your visible roster; use agent_roster for reviewer thread IDs."
USER_ROSTER_REFUSAL = "This reviewer is no longer in your visible roster."
NOTE_REFUSAL = "note must be at most 500 characters (got {length})."
CANCEL_REFUSAL = "Only the requester or document owner can cancel this review request"
ARTIFACT_REFUSAL = "Artifact not found"
THREAD_REFUSAL = "Thread not found"
SELF_REFUSAL = "You cannot request a review from yourself"
ROSTER_ERROR = "Could not load reviewers. Try again."
REVIEWER_REASON_COPY = {
    "owner_unaddressable": "Can't be reached right now",
    "owner_archived": "Archived",
    "owner_unavailable": "Not available right now",
    "owner_admission_refused": "Not accepting work right now",
}
DEFAULT_REVIEWER_UNAVAILABLE = "Not available right now"
REVIEWER_NOT_IN_ROSTER = "reviewer_not_in_roster"
DEFAULT_REQUEST_ERROR_CODE = "review_request_refused"
CANCEL_REASON = "Review request cancelled by its requester or document owner."
IN_REVIEW_REFUSAL = "A review is already in progress. Wait for it to finish, or cancel it and request a new review with your note."
DIFFERENT_TASK_REFUSAL = (
    "This reviewer already has an open review of this document, started from another task or "
    "none, so your task would not reach the reviewer. Wait for that review to finish, then request again."
)


class ReviewRequestError(ValueError):
    """An explicit review refusal with no durable request or plan effect."""

    def __init__(self, message: str, code: str = DEFAULT_REQUEST_ERROR_CODE):
        super().__init__(message)
        self.code = code


class ReviewRosterError(Exception):
    """The visible roster could not be read; never expose database details."""


@dataclass(frozen=True)
class ReviewerEligibility:
    choices: list[dict]
    refusals: dict[str, str]


@dataclass(frozen=True)
class ReviewActor:
    kind: str
    id: str
    thread_id: str
    user_id: str
    display: str


def reviewer_reason_text(reason: str) -> str:
    """Return the single user-facing label for an unavailable reviewer."""
    return REVIEWER_REASON_COPY.get(reason, DEFAULT_REVIEWER_UNAVAILABLE)


def _artifact(db, artifact_id: str, actor: ReviewActor):
    artifact = models.get_artifact(artifact_id, db=db)
    if artifact is None or artifact["state"] != "active" or not may_access_artifact(artifact["parent_thread_id"], actor.user_id, db=db):
        raise PermissionError(ARTIFACT_REFUSAL)
    return artifact


def reviewer_eligibility(db, artifact, actor: ReviewActor, *,
                         reviewer_id: str | None = None) -> ReviewerEligibility:
    """One roster/eligibility rule for picker and submit, with scoped admission.

    The picker checks each row once. Submit checks only its named recipient,
    and calls again under the same write lock after the final Plans effect.
    """
    if get_thread_for_user(actor.thread_id, actor.user_id, db=db) is None:
        raise PermissionError(THREAD_REFUSAL)
    refusals = {artifact["parent_thread_id"]: OWNER_REFUSAL}
    if actor.kind == "agent":
        refusals.setdefault(actor.id, SELF_REFUSAL)
    try:
        _caller, visible = agent_rows(actor.thread_id, db)
        corsia_agent_id = get_corsia_agent(db=db)
    except (sqlite3.OperationalError, CorsiaAgentSettingError) as exc:
        raise ReviewRosterError(ROSTER_ERROR) from exc
    choices = []
    for row in visible:
        thread_id = row["id"]
        if thread_id in refusals or (reviewer_id is not None and thread_id != reviewer_id):
            continue
        # The roster lists the CORSIA agent so agents can message it; it is never a document reviewer.
        if thread_id == corsia_agent_id:
            continue
        problem = feedback_delivery.recipient_problem(db, thread_id)
        if problem is not None:
            # Named for submit's refusal, never offered: a reviewer who cannot take the work is not a choice.
            refusals[thread_id] = problem
            continue
        choices.append({
            "id": thread_id, "name": row["title"] or thread_id,
            "responsibility": row["agent_responsibility"],
            "unavailable_reason": problem,
            "unavailable_text": reviewer_reason_text(problem) if problem is not None else None,
        })
    return ReviewerEligibility(choices, refusals)


def _reviewer(db, artifact, reviewer: str, actor: ReviewActor) -> None:
    eligible = reviewer_eligibility(db, artifact, actor, reviewer_id=reviewer)
    if reviewer in eligible.refusals:
        reason = eligible.refusals[reviewer]
        code = DEFAULT_REQUEST_ERROR_CODE if reason in {OWNER_REFUSAL, SELF_REFUSAL} else reason
        raise ReviewRequestError(reason, code=code)
    if not eligible.choices:
        raise ReviewRequestError(ROSTER_REFUSAL.format(id=reviewer), code=REVIEWER_NOT_IN_ROSTER)


def requester_name(db, row) -> str | None:
    """The requester's display name, or None when they can no longer be named."""
    if row["requester_kind"] == "agent":
        thread = db.execute("SELECT title FROM threads WHERE id=?", (row["requester_id"],)).fetchone()
        return thread["title"] if thread else None
    user = get_user(row["requester_id"], db=db)
    return user["name"] if user else None


def _view(db, row, comment_count: int | None = None, state: str | None = None) -> dict:
    """Expose the stored lifecycle with its comment count and derived, never stored, outcome."""
    result = dict(row)
    result["comment_count"] = request_comment_count(db, row) if comment_count is None else comment_count
    state = state or review_state(db, row)
    result["outcome"] = (
        "open" if state == "open" else "ended_without_comments" if result["comment_count"] == 0 else "ended"
    )
    return result


def get_request(db, request_id: str) -> dict:
    return _view(db, db.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone())


def _requesting_node(requester: ReviewActor, live: str | None) -> str | None:
    """Return only the server-resolved live Turn node for an agent request."""
    return (live or None) if requester.kind == "agent" else None


def _repeat(db, row, actor: ReviewActor, note: str | None, key: str, requesting: str | None = None) -> dict:
    keys = json.loads(row["client_ids"])
    if key in keys:
        return _view(db, row)
    if requesting and requesting != row["requesting_node_id"]:
        raise ReviewRequestError(DIFFERENT_TASK_REFUSAL)
    if note and row["state"] == "forked":
        # A fork has already frozen its instruction; silently accepting a
        # later note would claim the reviewer saw it when it could not.
        raise ReviewRequestError(IN_REVIEW_REFUSAL)
    if note and actor.kind == "agent":
        # A note is review text this requester is writing now, so Local only holds it
        # exactly as the create path holds a new request. It is refused before the
        # client_ids update, so a retry of a refused note is refused again instead of
        # finding its key recorded and returning success.
        refusal = _locality_refusal(db, actor, row["reviewer_thread_id"])
        if refusal is not None:
            raise ReviewRequestError(refusal)
    keys.append(key)
    db.execute("UPDATE doc_review_requests SET client_ids=? WHERE id=?", (json.dumps(keys), row["id"]))
    if note:
        public.append_review_note(db, row["node_id"], {
            **dict(row), "note": note, "requester_display": actor.display,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    return get_request(db, row["id"])


def _locality_refusal(db, requester: ReviewActor, reviewer_thread_id: str) -> str | None:
    """The refusal when a Local only requester's review question can't reach a cloud reviewer.

    A requester row that can't be read is not proof it isn't Local only, so it is held too.
    """
    from infra.local_only import send_held_text, send_needs_hold

    sender = db.execute("SELECT id,local_only,project_id FROM threads WHERE id=?", (requester.id,)).fetchone()
    recipient = db.execute("SELECT id,model,pending_model,title FROM threads WHERE id=?",
                           (reviewer_thread_id,)).fetchone()
    if (recipient is not None and sender is not None
            and not send_needs_hold(dict(sender), dict(recipient), db=db, emit_hold_event=False)):
        return None
    return send_held_text((recipient["title"] if recipient else None) or reviewer_thread_id, "review request",
                          "Send it with delegate_send, which holds the message for the person's approval, "
                          "or ask a local agent for the review.")


def request_review(db, artifact_id: str, reviewer_thread_id: str, requester: ReviewActor,
                   note: str | None, client_id: str, *, live_node_id: str | None = None) -> dict:
    """Queue one reviewer task, with retry-safe notes and no preemption."""
    key = validate_client_id(client_id)
    if key is None:
        # Reuse the canonical validator's refusal for an empty key.
        validate_client_id("")
    if note is not None and len(note) > 500:
        raise ReviewRequestError(NOTE_REFUSAL.format(length=len(note)))
    with write_transaction(db, scope="request_document_review") as connection:
        artifact = _artifact(connection, artifact_id, requester)
        _reviewer(connection, artifact, reviewer_thread_id, requester)
        prior = connection.execute(
            """SELECT r.* FROM doc_review_requests r WHERE artifact_id=? AND reviewer_thread_id=?
               AND EXISTS(SELECT 1 FROM json_each(r.client_ids) WHERE value=?)
               ORDER BY created_at LIMIT 1""", (artifact_id, reviewer_thread_id, key),
        ).fetchone()
        if prior is not None:
            return _view(connection, prior)
        # The write lock serializes the pending request check and insert.
        requesting = _requesting_node(requester, live_node_id)
        latest = _latest(connection, artifact_id, reviewer_thread_id)
        if latest is not None and is_open(connection, latest):
            return _repeat(connection, latest, requester, note, key, requesting)
        # A review question is a message, so Local only holds it too, before anything is written.
        # A retry of an already-created request returns above; new text on an open request is held
        # inside _repeat, so every route that carries this requester's text to the reviewer is checked.
        if requester.kind == "agent":
            refusal = _locality_refusal(connection, requester, reviewer_thread_id)
            if refusal is not None:
                raise ReviewRequestError(refusal)
        request_id = str(uuid.uuid4())
        request = {
            "id": request_id, "artifact_id": artifact_id,
            "requester_kind": requester.kind, "requester_id": requester.id,
            "reviewer_thread_id": reviewer_thread_id, "note": note,
            "fork_id": str(uuid.uuid4()), "requesting_node_id": requesting,
            "created_at": datetime.now(timezone.utc).isoformat(), "requester_display": requester.display,
        }
        connection.execute(
            """INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,
               reviewer_thread_id,note,client_ids,fork_id,requesting_node_id,state,state_changed_at,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,'forked',?,?)""",
            (request["id"], artifact_id, requester.kind, requester.id, reviewer_thread_id,
             note, json.dumps([key]), request["fork_id"], requesting, request["created_at"], request["created_at"]),
        )
        # Recheck admission under the same write lock.
        _reviewer(connection, artifact, reviewer_thread_id, requester)
        page = public.page_task(connection, reviewer_thread_id, artifact_id)
        if page is not None:
            from doceditor import page_reviews

            page_reviews.land(connection, request_id, page)
        result = get_request(connection, request_id)
        notify_change(connection, result, artifact)
        return result


def for_document(db, artifact_id: str) -> list[dict]:
    """Each reviewer's latest request, while it is open or ended without comments."""
    rows = db.execute(
        "SELECT * FROM doc_review_requests r WHERE artifact_id=? AND state!='withdrawn'"
        " AND NOT EXISTS (SELECT 1 FROM doc_review_requests later WHERE later.artifact_id=r.artifact_id"
        " AND later.reviewer_thread_id=r.reviewer_thread_id AND later.created_at>r.created_at)"
        " ORDER BY created_at,id", (artifact_id,))
    rows = rows.fetchall()
    counts = request_comment_counts(db, rows)
    listed = []
    for row in rows:
        state = review_state(db, row)
        view = _view(db, row, counts[row["id"]], state)
        # A request whose continuation task was deleted leaves the list.
        if state == "open" or (view["comment_count"] == 0 and state != "missing"):
            listed.append(view)
    return listed


def may_cancel(db, artifact, row, actor: ReviewActor) -> bool:
    """The requester or real thread owner may cancel; shared access is not ownership."""
    if row["requester_kind"] == actor.kind and row["requester_id"] == actor.id:
        return True
    owner_id = artifact["parent_thread_id"]
    if is_owner_sentinel(owner_id):
        return False
    if actor.kind == "agent":
        return owner_id == actor.thread_id
    return get_thread_for_user(owner_id, actor.user_id, db=db) is not None


def hand_to_task(connection, row, *, note: str | None, state: str, reason: str, keep_fork: bool = False) -> dict:
    """Put a forked request on its reviewer's task for the page, joining the page's one task, and
    hand it back with ``reason``. A request already on an open task stays there. ``keep_fork`` keeps
    the fork id a waiting review would run as. Returns the request as the task reads it."""
    from doceditor.page_breaks import settled

    request = {**dict(row), "requester_display": requester_name(connection, row) or "the requester", "note": note}
    node_id = row["node_id"]
    if node_id is None or settled(connection, str(node_id)):
        node_id = public.create_review_node(connection, row["reviewer_thread_id"], request).node_id
    connection.execute("UPDATE doc_review_requests SET node_id=?,fork_id=? WHERE id=?",
                       (node_id, row["fork_id"] if keep_fork else None, row["id"]))
    transition(connection, row["id"], state, reason=reason)
    plan_id = public.get_node(node_id, db=connection).plan_id
    after_commit(connection, lambda: public.notify_after_commit((plan_id,), db=connection))
    return request


def escalate_fork(db, request_id: str, *, reason: str = "limit",
                  state: Literal["handed_back", "failed"] | None = None) -> dict | None:
    """Turn an unfinished fork into the established reviewer node exactly once.

    A fork that held its page's claim lets go with no last read, and the failure starts no run, whatever
    the reason; at an account usage limit the page is blocked until the reviewer's
    next break.
    """
    from doceditor import page_reviews

    with write_transaction(db, scope="escalate_document_review_fork") as connection:
        row = connection.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
        if row is None or row["state"] != "forked":
            return None
        comment_count = request_comment_count(connection, row)
        state = state or ("handed_back" if reason == "limit" else "failed")
        note = "\n\n".join(part for part in (row["note"], continuation(comment_count, reason)) if part)
        joined = page_reviews.open_page_task(connection, row)
        request = hand_to_task(connection, row, note=note, state=state, reason=reason)
        page_reviews.let_go(connection, row, reason=reason, joined=(joined, request))
        artifact = models.get_artifact(row["artifact_id"], db=connection)
        if artifact is not None:
            notify_change(connection, request, artifact)
        return get_request(connection, request_id)


def cancel(db, request_id: str, actor: ReviewActor) -> dict:
    with write_transaction(db, scope="cancel_document_review") as connection:
        row = connection.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise PermissionError(ARTIFACT_REFUSAL)
        artifact = _artifact(connection, row["artifact_id"], actor)
        if not may_cancel(connection, artifact, row, actor):
            raise PermissionError(CANCEL_REFUSAL)
        if not is_open(connection, row):
            return _view(connection, row)
        transition(connection, request_id, "withdrawn")
        from doceditor import page_reviews

        page_reviews.let_go(connection, row, withdrawn=True)
        if row["state"] in FALLBACK_STATES:
            # On the page's one task, a cancel ends only this review while anything else there is open.
            if feedback_settlement.holds_other_open_input(connection, row["node_id"], request_id=row["id"]):
                public.note_review_withdrawn(connection, row["node_id"], {
                    **dict(row), "requester_display": requester_name(connection, row) or "the requester",
                })
            else:
                public.close_review_node(connection, row["node_id"], reason=CANCEL_REASON)
        result = get_request(connection, request_id)
        notify_change(connection, result, artifact)
        return result


def _latest(db, artifact_id: str, reviewer_thread_id: str):
    """The reviewer's latest request on this document, whatever its state."""
    return db.execute(
        "SELECT * FROM doc_review_requests WHERE artifact_id=? AND reviewer_thread_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
        (artifact_id, reviewer_thread_id)).fetchone()


def has_open_review(db, artifact_id: str, reviewer_thread_id: str) -> bool:
    """Whether this reviewer's latest request on this document is still open."""
    latest = _latest(db, artifact_id, reviewer_thread_id)
    return latest is not None and is_open(db, latest)


def move_identity(db, *, from_artifact_id: str, to_artifact_id: str) -> int:
    """Carry this document's review requests to the identity that replaces it; returns how many.

    A request is an ask of one reviewer thread about one document, and nothing in it is keyed by
    document beyond ``artifact_id`` itself: no unique index covers it, and its comments are followed
    by id. So a request that was open before a promote is still open on the promoted document, with
    the same reviewer, client ids and state -- including a request that was handed back, whose
    history stays readable where the document now lives.
    """
    return db.execute(
        "UPDATE doc_review_requests SET artifact_id=? WHERE artifact_id=?",
        (to_artifact_id, from_artifact_id),
    ).rowcount


def holds_rows(db, artifact_id: str) -> bool:
    """True when this document already has review requests (`doceditor.comment_transfer`)."""
    return db.execute(
        "SELECT 1 FROM doc_review_requests WHERE artifact_id=? LIMIT 1", (artifact_id,)
    ).fetchone() is not None
