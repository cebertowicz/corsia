"""Shared HTTP refusal mapping for document suggestion decisions."""

from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from doceditor.comment_actions import CommentActionError
from doceditor.comment_action_errors import CommentSelectionChanged, UnrecordedKept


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

    A header holds plain ASCII and a project or file can have any name, so it is percent-encoded.
    """
    return {"X-Corsia-Agent-Remedy": quote(exc.message)} if exc.kind == "other_project" else None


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


def unrecorded_refusal(exc: UnrecordedKept) -> JSONResponse:
    """Render the leftover-case refusal: the words each affected card says, the reference its log
    line carries, and the ids whose accepted text stayed in the document."""
    return JSONResponse(
        {"detail": exc.message, "kind": exc.kind, "reference": exc.reference, "landed": list(exc.landed)},
        status_code=comment_action_status(exc))
