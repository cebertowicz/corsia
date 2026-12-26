"""Only a signed-in person changes where a project's models may run, with an audit line for each.

The project cloud switch and a server's private mark decide which models may receive a
thread's content. An agent or service token can read them; it cannot widen or narrow them.
Every attempt is logged by subject, name and token kind (``session``, ``api``, ``lifecycle``).
The name can come from the caller, so it is written quoted and escaped: one event, one line.
"""

from __future__ import annotations

from fastapi import HTTPException
from loguru import logger

from infra.auth import is_person_session

PERSON_ONLY = "Only the signed-in person can change where models run. Change it in CORSIA while signed in."


def _token_kind(user: dict) -> str:
    return str(user.get("token_kind") or "unknown")


def require_person_for_locality(user: dict, *, subject: str, name: str) -> None:
    """Refuse a locality-policy write unless the caller holds a person's session."""
    if not is_person_session(user):
        logger.warning(
            "locality policy write refused: subject={} name={!r} token_kind={}",
            subject, name, _token_kind(user),
        )
        raise HTTPException(403, PERSON_ONLY)
    # The caller writes after this returns, so the line says what is known here.
    logger.info("locality policy write allowed: subject={} name={!r} token_kind={}", subject, name, _token_kind(user))
