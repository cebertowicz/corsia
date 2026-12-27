"""Refuse local-model setup off macOS, and what only the signed-in person may do with a local model."""

from contextlib import asynccontextmanager
from typing import AsyncIterator, NoReturn
from urllib.parse import quote

from fastapi import HTTPException
from loguru import logger

from infra.auth import is_person_session
from llm import local_setup_gates
from llm.local_model_load import seat_lock
from llm.providers import for_provider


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


def require_person_for_settings_download(repo_id: str, user: dict) -> None:
    """Refuse an agent the Settings download, which also loads the model: its own route checks the name first."""
    if not is_person_session(user):
        _refuse(user, "local", repo_id, status=403, reason=(
            "Only the signed-in person can download a model this way, in Settings › Providers. An agent downloads one with "
            "POST /api/settings/network-servers/{server_id}/models/download."
        ))


async def require_person_for_model(server: dict, model_id: str, user: dict) -> None:
    """Refuse an agent's load or pin of a model that only the signed-in person may load or keep loaded.

    Call it holding ``seat_lock``, and send the load or the pin before letting go: an agent's download takes the
    same lock to start, so none starts between this check and the change. What the server does with the name
    later is ``free_model_name``'s and ``require_one_copy``'s to keep safe.
    """
    if is_person_session(user):
        return
    refused = await for_provider(server["provider"]).person_only_model({"server_id": server["id"]}, model_id)
    if refused is not None:
        _refuse(user, server["id"], model_id, status=refused["status"], reason=refused["message"])


async def require_one_copy(server_id: str, name: str, user: dict) -> None:
    """Refuse an agent's delete of a model name that two models on this computer share."""
    from llm.providers.omlx_model_names import shared_name

    if is_person_session(user):
        return
    refused = await shared_name({"server_id": server_id}, name)
    if refused is not None:
        _refuse(user, server_id, name, status=refused["status"], reason=refused["message"])


@asynccontextmanager
async def free_model_name(server: dict, repo_id: str, user: dict) -> AsyncIterator[None]:
    """Start a download inside this: it refuses an agent one that would replace a model here or share its name.

    An agent's waits for any load on the server to end. Nothing asks Hugging Face while holding the seat's lock.
    """
    if is_person_session(user):
        yield
        return
    provider, cfg = for_provider(server["provider"]), {"server_id": server["id"]}
    names: dict[str, set[str]] = {}
    while True:
        async with seat_lock(server["id"]):
            refused = await provider.name_taken(cfg, repo_id, names)
            if refused is None:
                yield
                return
        if "look_up" in refused:
            refused = await provider.look_up_names(cfg, refused["look_up"], names)
        if refused is not None:
            _refuse(user, server["id"], repo_id, status=refused["status"], reason=refused["message"])
