"""Shared HTTP refusal mapping for document suggestion decisions."""

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from doceditor.comment_actions import CommentActionError
from doceditor.comment_action_errors import CommentSelectionChanged


COMMENT_ACTION_HTTP_STATUS = {
    "not_found": 404,
    "not_suggestion": 400,
    "decision": 400,
    "not_author": 403,
    "not_owner": 403,
    "other_project": 403,
    "region_shape": 400,
    "region_bounds": 400,
    "region_target": 400,
    "no_viewing_thread": 400,
    "tag_unavailable": 400,
    "mention_position": 400,
}


def comment_action_status(exc: CommentActionError) -> int:
    """Return the status shared by every refused document-comment action."""
    return COMMENT_ACTION_HTTP_STATUS.get(exc.kind, 409)


def _agent_remedy(exc: CommentActionError) -> dict[str, str] | None:
    """The header ``corsia_api`` passes on to its caller, which otherwise sees only a status.

    It drops a remedy that isn't plain text of this length, and a header can't hold every file name.
    """
    text = exc.message
    if exc.kind != "other_project" or len(text) > 512 or not (text.isascii() and text.isprintable()):
        return None
    return {"X-Corsia-Agent-Remedy": text}


def action_exception(exc: CommentActionError) -> HTTPException:
    """The HTTP answer for a refused comment action on an agent's route."""
    return HTTPException(comment_action_status(exc), exc.message, headers=_agent_remedy(exc))


def selection_refusal(exc: CommentSelectionChanged) -> JSONResponse:
    """Render a 409 for a comment whose selection or diagram changed, with the kind the browser acts on."""
    return JSONResponse({"detail": str(exc), "kind": exc.kind}, status_code=409)


def decision_refusal(exc: CommentActionError) -> JSONResponse:
    """Render a stable JSON refusal for a document-comment action."""
    return JSONResponse(
        {"detail": exc.message, "kind": exc.kind}, status_code=comment_action_status(exc), headers=_agent_remedy(exc))
