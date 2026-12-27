"""Refuse local-model setup off macOS, and what only the signed-in person may do with a local model."""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, NoReturn
from urllib.parse import quote

from fastapi import HTTPException
from loguru import logger

from infra.auth import is_person_session
from llm import local_setup_gates
from llm.providers import for_provider


# One for each server, held from a download's name check until the download has started. That check can wait on
# Hugging Face while an earlier download of the same model ends, and an agent must not load the model in between.
_CHECKS: dict[str, asyncio.Lock] = {}


def _checking(server: dict) -> asyncio.Lock:
    return _CHECKS.setdefault(server["id"], asyncio.Lock())


def require_local_model_host() -> None:
    if local_setup_gates.host_never_runs_local():
        raise HTTPException(409, detail={
            "code": "never_local_host",
            "message": "Local models don't run on this computer. Connect a provider.",
        })


def _refuse(user: dict, server_id: str, name: str, *, status: int, reason: str) -> NoReturn:
    """Raise an agent's refusal, and log the attempt by server and name, never a value.

    The name comes from the caller, so the log quotes and escapes it and the header percent-encodes it.
    ``corsia_api`` drops an error's body and shows an agent a 403's header instead.
    """
    logger.warning(
        "local model change refused: server={!r} name={!r} status={} token_kind={} thread={}",
        server_id, name, status, user.get("token_kind") or "unknown", user.get("thread_id") or "none",
    )
    headers = {"X-Corsia-Agent-Remedy": quote(reason)} if status == 403 else None
    raise HTTPException(status, detail=reason, headers=headers)


def require_person_for_setting(refused: tuple[str, str] | None, user: dict, server_id: str) -> None:
    """Refuse an agent's write of a setting that is the signed-in person's: its name and what to tell the agent."""
    if refused is not None and not is_person_session(user):
        _refuse(user, server_id, refused[0], status=403, reason=refused[1])


async def require_person_for_model(server: dict, model_id: str, user: dict) -> None:
    """Refuse an agent that loads a model, or keeps one loaded, that only the signed-in person may."""
    if is_person_session(user):
        return
    async with _checking(server):
        refused = await for_provider(server["provider"]).person_only_model({"server_id": server["id"]}, model_id)
    if refused is not None:
        _refuse(user, server["id"], model_id, status=refused["status"], reason=refused["message"])


@asynccontextmanager
async def free_model_name(server: dict, repo_id: str, user: dict) -> AsyncIterator[None]:
    """Start a download inside this: it refuses an agent one that would replace a model here or share its name."""
    if is_person_session(user):
        yield
        return
    async with _checking(server):
        refused = await for_provider(server["provider"]).name_taken({"server_id": server["id"]}, repo_id)
        if refused is not None:
            _refuse(user, server["id"], repo_id, status=refused["status"], reason=refused["message"])
        yield
