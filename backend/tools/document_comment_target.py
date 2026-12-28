"""Document-target resolution and shared validation for the document comment tools.

The document comment tools (``documents``, ``document_reviews``, ``document_feedback``,
``document_open``) and the live-preview comment path each resolve a comment's document target and
validate a creation the same way, so they import these from here rather than repeat the rules.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doceditor.comment_action_errors import CommentActionError, not_active_message
from doceditor.comment_actions import validate_create
from doceditor.comment_recipients import started_or_tagged_on_thread, was_sent_thread
from doceditor.comments import get_comment, validate_client_id
from doceditor.feedback_state import has_pending_for_document
from doceditor.review_lifecycle import pending_request
from infra.auth import may_access_artifact
from registry import models as registry_models
from registry import service as registry_service
from tools.artifact_tool_helpers import artifact_file, names_local_file


def json_result(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True)


def _asked_of_agent(db, artifact_id: str, agent_id: str, *, own_feedback: bool) -> bool:
    """Whether this call finishes a review of the document this agent was asked for."""
    return pending_request(db, artifact_id, agent_id) is not None or (
        own_feedback and has_pending_for_document(
            db, author_kind="agent", author_id=agent_id, artifact_id=artifact_id)
    )


def document_refusal(
    art: dict[str, Any] | None, path: str | None, actor_thread_id: str | None, db,
    *, named: str | None = None, comment_id: str | None = None, own_feedback: bool = False,
) -> str | None:
    """Why this agent may not use a file in a project it is outside of, or None.

    A project's shared documents are inside its wall like its other files. These registered
    documents stay open:

    - One it has an open request to review, which the person can make from any project.
    - One it still has unsent or undelivered feedback on, for the call that sends that feedback
      (``own_feedback``): a review can end before its feedback reaches the owner.
    - Outside a Local only project, the one comment thread (named by any of its comments,
      ``comment_id``) this agent started or was tagged on.

    ``named`` is what the caller gave when it wasn't the path.
    """
    from tools.project_fence import fence_for_thread

    if actor_thread_id is None or not path or not names_local_file(path):
        return None
    fence = fence_for_thread(actor_thread_id, db=db)
    root = fence.matching_root(Path(path))
    if root is None:
        return None
    if art is not None:
        if _asked_of_agent(db, art["id"], actor_thread_id, own_feedback=own_feedback):
            return None
        if not root.local_only and comment_id and started_or_tagged_on_thread(
            db, art["id"], comment_id, actor_thread_id
        ):
            return None
    return fence.refusal(Path(path), leasable=False, named=named)


def comment_refusal(
    db, art: dict[str, Any], comment: dict[str, Any], actor_thread_id: str | None, *, whole_document: bool = False,
) -> str | None:
    """Why this agent may not reply to or change this comment, or None.

    The document's own rule, except in a thread this agent was sent: it can always answer that.
    ``whole_document`` is for a call that also reaches other threads, so being in this one isn't enough.
    """
    comment_id = str(comment["id"])
    if actor_thread_id is None or (not whole_document and was_sent_thread(db, comment, actor_thread_id)):
        return None
    return document_refusal(
        art, artifact_file(art), actor_thread_id, db, named=comment_id,
        comment_id=None if whole_document else comment_id)


def _refuse(refusal: str | None) -> None:
    if refusal is not None:
        raise PermissionError(refusal)


def resolve_doc_target(
    *,
    doc_path: str | None,
    artifact_id: str | None,
    actor_thread_id: str | None,
    user_id: str,
    db,
    allow_register: bool,
    comment_id: str | None = None,
    own_feedback: bool = False,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """Return a target's artifact id, path and registration; ``actor_thread_id`` is None for the person.

    ``comment_id`` names the one comment thread a call reads, and ``own_feedback`` marks the call that
    only sends what this agent already wrote: ``document_refusal`` lets each through where it is due.
    """
    if artifact_id:
        art = registry_models.get_artifact(artifact_id, db=db)
        if art is None or art["state"] != "active":
            raise ValueError(not_active_message(artifact_id))
        if not may_access_artifact(art["parent_thread_id"], user_id, db=db):
            raise PermissionError("Artifact not found")
        _refuse(document_refusal(
            art, artifact_file(art), actor_thread_id, db, named=artifact_id, comment_id=comment_id,
            own_feedback=own_feedback))
        return art["id"], art["path"], None

    normalized = registry_service.normalize_file_path(doc_path, db=db)
    if normalized is None:
        raise ValueError(f"doc_path is outside the registrable roots: {doc_path}")
    canonical, _zone, _tmp = normalized
    art = registry_service.resolve_file_identity(canonical, db=db)
    _refuse(document_refusal(
        art, canonical, actor_thread_id, db, comment_id=comment_id, own_feedback=own_feedback))
    if art is not None:
        if not may_access_artifact(art["parent_thread_id"], user_id, db=db):
            raise PermissionError("Artifact not found")
        return art["id"], art["path"] or canonical, None
    if not allow_register:
        return None, canonical, None
    return None, canonical, {"path": canonical}


def validate_comment_request(body, parent_id, review, quote, replacement, doc_path, artifact_id, client_id,
                             region=None, insert_after=False):
    """Map shared creation validation to the native-tool error surface."""
    try:
        text = validate_create(body=body, parent_id=parent_id, review=review, quote=quote,
                               replacement=replacement, doc_path=doc_path, artifact_id=artifact_id, region=region,
                               insert_after=insert_after)
        return None, text, validate_client_id(client_id)
    except (CommentActionError, ValueError) as exc:
        return f"Error: {exc}", "", None


def resolve_comment_target(db, actor_thread_id, actor, parent_id, kwargs):
    """Authorize the target without reading loop-owned anchor state.

    A reply passes the same project check as a new comment, except in a thread this agent was sent.
    """
    register_spec = doc_path = None
    if parent_id:
        parent = get_comment(parent_id, db=db)
        art = registry_models.get_artifact(parent["artifact_id"], db=db) if parent else None
        if parent is None or art is None or not may_access_artifact(
            art["parent_thread_id"], actor["user_id"], db=db
        ):
            raise PermissionError("parent_id does not reference an accessible comment")
        _refuse(comment_refusal(db, art, parent, actor_thread_id))
        artifact_id = parent["artifact_id"]
    else:
        artifact_id, doc_path, register_spec = resolve_doc_target(
            doc_path=kwargs.get("doc_path"),
            artifact_id=kwargs.get("artifact_id"),
            actor_thread_id=actor_thread_id,
            user_id=actor["user_id"],
            db=db,
            allow_register=True,
        )
    return artifact_id, doc_path, register_spec
