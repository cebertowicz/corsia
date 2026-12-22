"""The install's relay connection: read it, set it up, remove it.

For a signed-in person or the CORSIA agent only. The token is taken from the header, never the URL,
and nothing here returns the private key or says where it is.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger

import infra.relay_key as relay_key
from infra import relay_client, relay_settings
from infra.auth import is_person_session, owns_thread, require_user_header_only
from infra.database import get_db
from infra.db_async import run_off_db, run_in_db, run_read

router = APIRouter(prefix="/api/relay", tags=["relay"])
_REFUSAL = "Only the signed-in person or the CORSIA agent can see or change the relay connection."
_changing = asyncio.Lock()  # one change at a time, so a key and its saved connection always match


def _is_corsia_agent(thread_id: str) -> bool:
    from infra.corsia_agent import is_corsia_agent

    return is_corsia_agent(thread_id, db=get_db())


async def _allowed(user: dict = Depends(require_user_header_only)) -> dict:
    """The caller, when it is a person's session or the CORSIA agent's own call; anyone else is refused."""
    thread_id = user.get("thread_id")
    if is_person_session(user):
        return user
    if user.get("token_kind") == "internal" and thread_id and await run_read(_is_corsia_agent, thread_id):
        return user
    logger.warning("relay connection call refused: token_kind={} thread={}", user.get("token_kind"), thread_id)
    raise HTTPException(403, _REFUSAL, headers={"X-Corsia-Agent-Remedy": _REFUSAL})


def _audit(action: str, user: dict, connection: relay_settings.Connection | None) -> None:
    who = f"person {user['id']}" if is_person_session(user) else f"agent {user['thread_id']}"
    logger.info("relay connection {} by {}: address={} agent={}", action, who,
                connection and connection.address, connection and connection.agent_thread_id)


def _public_key() -> str | None:
    try:
        return relay_key.public_half(relay_key.load())
    except relay_key.KeyUnusable:
        return None


async def _view(connection: relay_settings.Connection | None) -> dict[str, object]:
    if connection is None:
        return {"configured": False}
    return {
        "configured": True, "address": connection.address, "agent_thread_id": connection.agent_thread_id,
        "public_key": await run_off_db(_public_key), **relay_client.client.status(),
    }


@router.get("/connection")
async def get_connection(user: dict = Depends(_allowed)) -> dict[str, object]:
    return await _view(await run_read(relay_settings.saved))


@router.put("/connection")
async def put_connection(body: dict, user: dict = Depends(_allowed)) -> dict[str, object]:
    """Save the connection and start it. The reply's ``public_key`` is what the relay's operator enrols."""
    address, agent = body.get("address"), body.get("agent_thread_id")
    if (problem := relay_settings.address_problem(address)) is not None:
        raise HTTPException(400, problem)
    if not isinstance(agent, str) or not await run_read(lambda: owns_thread(agent, user["id"], db=get_db())):
        raise HTTPException(400, "agent_thread_id must name one of your agents")
    connection = relay_settings.Connection(address, agent, user["id"])
    async with _changing:
        configured = await run_read(relay_settings.saved) is not None
        try:
            # A key that went missing from a saved connection is never quietly replaced: the relay
            # knows only the old one, and its loss should be seen.
            await run_off_db(relay_key.load if configured else relay_key.create)
        except relay_key.KeyUnusable as error:
            raise HTTPException(409, str(error)) from None
        await run_in_db(relay_settings.save, connection)
        _audit("saved", user, connection)
        await relay_client.client.start(connection)
    return await _view(connection)


@router.delete("/connection")
async def delete_connection(user: dict = Depends(_allowed)) -> dict[str, object]:
    """Stop the connection, forget it and delete its key. The relay's operator removes the public half there."""
    async with _changing:
        connection = await run_read(relay_settings.saved)
        await relay_client.client.stop()
        await run_in_db(relay_settings.forget)
        await run_off_db(relay_key.remove)
        _audit("removed", user, connection)
    return await _view(None)
