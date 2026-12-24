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
from registry.shared_principals import is_shared_document_path


def json_result(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True)


def _asked_of_agent(db, artifact_id: str, agent_id: str, *, own_feedback: bool) -> bool:
    """Whether this call finishes a review of the document this agent was asked for."""
    return pending_request(db, artifact_id, agent_id) is not None or (
        own_feedback and has_pending_for_document(
            db, author_kind="agent", author_id=agent_id, artifact_id=artifact_id)
    )


def _check_project(
    art: dict[str, Any] | None, path: str | None, actor_thread_id: str | None, db,
    *, comment_id: str | None, own_feedback: bool,
) -> None:
    """Refuse a file in a project this agent is outside of, unless it is one of these registered documents.

    - One it has an open request to review, which the person can make from any project.
    - One it still has unsent or undelivered feedback on, for the call that sends that feedback
      (``own_feedback``): a review can end before its feedback reaches the owner.
    - Outside a Local only project, one its project shares, or the one comment thread
      (named by any of its comments, ``comment_id``) this agent started or was tagged on.
    """
    from infra.config import WORKSPACE
    from tools.project_fence import fence_for_thread

    if actor_thread_id is None or not path or "://" in path:
        return
    fence = fence_for_thread(actor_thread_id, db=db)
    root = fence.matching_root(Path(path))
    if root is None:
        return
    if art is not None:
        if _asked_of_agent(db, art["id"], actor_thread_id, own_feedback=own_feedback):
            return
        if not root.local_only and (
            (comment_id and started_or_tagged_on_thread(db, art["id"], comment_id, actor_thread_id))
            or is_shared_document_path(path, workspace=WORKSPACE, db=db)
        ):
            return
    raise PermissionError(fence.refusal(Path(path), leasable=False))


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
    only sends what this agent already wrote: ``_check_project`` lets each through where it is due.
    """
    if artifact_id:
        art = registry_models.get_artifact(artifact_id, db=db)
        if art is None or art["state"] != "active":
            raise ValueError(not_active_message(artifact_id))
        if not may_access_artifact(art["parent_thread_id"], user_id, db=db):
            raise PermissionError("Artifact not found")
        _check_project(art, art["path"], actor_thread_id, db, comment_id=comment_id, own_feedback=own_feedback)
        return art["id"], art["path"], None

    normalized = registry_service.normalize_file_path(doc_path, db=db)
    if normalized is None:
        raise ValueError(f"doc_path is outside the registrable roots: {doc_path}")
    canonical, _zone, _tmp = normalized
    art = registry_service.resolve_file_identity(canonical, db=db)
    _check_project(art, canonical, actor_thread_id, db, comment_id=comment_id, own_feedback=own_feedback)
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

    A reply passes the same project check as a new comment, except in a thread this agent was sent:
    it can always answer that.
    """
    register_spec = doc_path = None
    if parent_id:
        parent = get_comment(parent_id, db=db)
        art = registry_models.get_artifact(parent["artifact_id"], db=db) if parent else None
        if parent is None or art is None or not may_access_artifact(
            art["parent_thread_id"], actor["user_id"], db=db
        ):
            raise PermissionError("parent_id does not reference an accessible comment")
        if not was_sent_thread(db, parent, actor_thread_id):
            _check_project(art, art["path"], actor_thread_id, db, comment_id=parent_id, own_feedback=False)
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
