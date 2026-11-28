"""Urgent notifications routes (R13, R16): the signing key's public half, and the send log.

`POST /api/push/key` is the person's alone (a signed-in session): the first Enable creates the key pair once and gets
its public half, which the page needs before it can subscribe. `GET /api/push/log` is read only, for the person and
for the CORSIA agent's daily health check through `corsia_api`; no other agent reads it. Neither route ever carries
the private key, an endpoint or a push-service answer.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

import infra.urgent_push_log as urgent_push_log
from infra import push_key
from infra.auth import is_person_session, require_human_user, require_user
from infra.corsia_agent import is_corsia_agent
from infra.db_async import run_in_db, run_read

router = APIRouter(prefix="/api/push", tags=["push"])


def _person_or_corsia_agent(user: dict = Depends(require_user)) -> dict:
    thread_id = user.get("thread_id")
    if is_person_session(user) or (user.get("token_kind") == "internal" and isinstance(thread_id, str) and is_corsia_agent(thread_id)):
        return user
    raise HTTPException(403, "Only the signed-in person or the CORSIA agent can read the urgent push log.")


@router.post("/key")
async def create_key(user: dict = Depends(require_human_user)) -> dict:
    """The application server key (public half). Creates the key pair on the first call; every later call returns the same one."""
    return {"public_key": await run_in_db(push_key.ensure_key)}


@router.get("/log")
async def read_log(user: dict = Depends(_person_or_corsia_agent)) -> dict:
    """The last day's send log rows, oldest first."""
    return {"rows": await run_read(urgent_push_log.recent)}
