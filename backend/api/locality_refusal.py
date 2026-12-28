"""The 409 for a Local only refusal, rendered from its typed fields per audience.

The governance owner owns the person's wording; the agent text is in ``prompts.cloud_off``.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi.responses import JSONResponse

from infra.internal_principal import current_internal_user
from infra.local_only import LocalityRefused


def locality_refused_response(exc: LocalityRefused, *, turning_on: bool = False) -> JSONResponse:
    """Map a ``LocalityRefused`` to the person-facing 409 every route returns."""
    if not exc.ready_local_selectors:
        message = "No local model is ready. Set up a local model in Settings, then try again."
    elif turning_on:
        message = "Switch this chat to a local model first, then turn on Local only."
    else:
        message = "This chat is Local only, so choose a local model and try again."
    return JSONResponse(status_code=409, content={"code": exc.code, "message": message})


def agent_locality_refused_response(exc: LocalityRefused) -> JSONResponse:
    """The agent routes' 409: the same recovery text the agent's tools return.

    ``corsia_api`` never shows an agent a failed answer's body, so an in-process call also gets the
    text in the header that tool passes on. The list of ready models has no limit of its own: the
    tool stops reading a body past its size limit, and an HTTP caller, who reads the body, is not
    sent a header that long.
    """
    text = str(exc)
    headers = {"X-Corsia-Agent-Remedy": quote(text)} if current_internal_user() else None
    return JSONResponse(status_code=409, content={"code": exc.code, "message": text}, headers=headers)
