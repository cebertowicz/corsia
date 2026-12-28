"""Document review list projection; the service owns all permission rules."""
from __future__ import annotations

from loguru import logger

from doceditor import comment_recipients, review_requests as reviews


def _thread_names(db, rows: list[dict]) -> dict[str, str]:
    ids = {row["reviewer_thread_id"] for row in rows}
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    return {
        row["id"]: row["title"] or row["id"]
        for row in db.execute(f"SELECT id,title FROM threads WHERE id IN ({placeholders})", tuple(ids))
    }


def _requester_name(db, row, actor: reviews.ReviewActor) -> str:
    if actor.display and row["requester_kind"] == "user" and actor.kind == "user" and actor.id == row["requester_id"]:
        return actor.display
    return reviews.requester_name(db, row) or row["requester_id"]


def document_reviews(db, artifact_id: str, actor: reviews.ReviewActor) -> dict:
    """Read the accessible requests and optionally the viewing thread's roster.

    A roster failure is distinct from an empty roster and leaves request rows
    available. The helper checks the viewing thread's user before any roster
    read, after the artifact access check here.
    """
    artifact = reviews._artifact(db, artifact_id, actor)
    rows = reviews.for_document(db, artifact_id)
    names = _thread_names(db, rows)
    result: dict[str, object] = {"reviews": [
        {
            **row, "reviewer_name": names.get(row["reviewer_thread_id"], row["reviewer_thread_id"]),
            "requester_name": _requester_name(db, row, actor),
            "may_cancel": row["outcome"] == "open" and reviews.may_cancel(db, artifact, row, actor),
        }
        for row in rows
    ]}
    if not actor.thread_id:
        return result
    try:
        eligible = reviews.reviewer_eligibility(db, artifact, actor)
    except reviews.ReviewRosterError as exc:
        logger.warning("document reviewers roster read failed for {}: {}", artifact_id, repr(exc.__cause__ or exc))
        result["reviewers_error"] = "roster_error"
    else:
        requested = {row["reviewer_thread_id"] for row in rows if row["outcome"] == "open"}
        result["reviewers"] = [
            {**row, "requested": row["id"] in requested} for row in eligible.choices
        ]
    # Its own step: a tag roster that cannot be read leaves the reviewer list above as it is.
    try:
        result["taggable_agents"] = comment_recipients.taggable_agents(
            db, user_id=actor.user_id, thread_id=actor.thread_id,
        )
    except comment_recipients.TagValidationError as exc:
        raise PermissionError(str(exc)) from exc
    except reviews.ReviewRosterError as exc:
        logger.warning("document tag roster read failed for {}: {}", artifact_id, repr(exc.__cause__ or exc))
        result["taggable_agents_error"] = "roster_error"
    return result
