"""Lifecycle and daemon settings routes for network servers."""

from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel

from infra.auth import is_person_session, require_user
from infra.db_async import run_in_db
from infra.failure_reference import new_reference
from infra.product_events import emit_product_event
from infra.state.ws import notify_models_changed
from llm import network_discovery as nd
from llm.providers import for_provider

router = APIRouter(tags=["network-servers"])
log = logging.getLogger(__name__)


def _require_person_for(refused: tuple[str, str] | None, user: dict, server_id: str) -> None:
    """Refuse an agent's write of a setting that is the signed-in person's, and log the attempt without its value.

    The name comes from the caller, so the log quotes and escapes it and the header percent-encodes it.
    ``corsia_api`` drops an error's body and shows an agent this header instead.
    """
    if refused is None or is_person_session(user):
        return
    name, reason = refused
    logger.warning(
        "model server setting refused: server={!r} name={!r} token_kind={} thread={}",
        server_id, name, user.get("token_kind") or "unknown", user.get("thread_id") or "none",
    )
    raise HTTPException(403, detail=reason, headers={"X-Corsia-Agent-Remedy": quote(reason)})


def _remember_managed_choice(server: dict, running: bool) -> None:
    """The person's Start or Stop on CORSIA's own local model decides whether startup runs it."""
    from infra import settings
    from llm.managed_omlx_binary import is_corsia_managed_server

    if is_corsia_managed_server(server):
        settings.save_setting_merge("providers", {server["provider"]: {"autoStart": running}})


@router.post("/{server_id}/lifecycle/{action}")
async def lifecycle_action(server_id: str, action: str):
    if action not in ("start", "stop", "reload"):
        raise HTTPException(400, detail=f"Invalid lifecycle action: {action}")

    server = await run_in_db(nd.get_server, server_id)
    if not server or (server.get("status") == "removed" and action != "stop"):
        raise HTTPException(404, detail="Server not found")

    provider = server.get("provider", "")

    if action == "reload":
        from llm.catalog import discover_network_models
        result = await discover_network_models(server_id)
        if result.get("ok"):
            notify_models_changed()
            return {
                "ok": True,
                "message": f"Discovered {result.get('discovered', 0)} model(s)",
                **{k: v for k, v in result.items() if k != "ok"},
            }
        ref = new_reference("local")
        log.warning("Model list refresh failed reference=%s: %s", ref, result.get("error"))
        return {
            "ok": False,
            "message": "Couldn’t refresh the model list. Try again.",
            "ref": ref,
        }

    try:
        provider_module = for_provider(provider)
    except ValueError:
        return {
            "ok": False,
            "message": f"No lifecycle provider module for provider '{provider}'",
        }

    cfg = {"server_id": server_id}
    if action == "start":
        result = await provider_module.start_server(cfg)
    else:
        result = await provider_module.stop_server(cfg)

    if result.get("ok"):
        if action == "start":
            await run_in_db(nd.update_server_status, server_id, status="online")
        elif action == "stop":
            await run_in_db(nd.update_server_status, server_id, status="offline")
        await run_in_db(_remember_managed_choice, server, action == "start")
    else:
        # The reference ties the failure the person sees to this line, which carries its cause.
        error = result.pop("error", None) or result.get("message")
        result = {**result, "ref": new_reference("local")}
        log.warning("Local server %s failed reference=%s: %s", action, result["ref"], error)

    return result


@router.delete("/{server_id}")
async def remove_server(server_id: str):
    """Remove a server. CORSIA's own is stopped first, and kept if that can't be confirmed; a person's is never stopped."""
    from llm.managed_omlx_binary import is_corsia_managed_server
    from llm.providers.omlx_supervisor import stop_confirmed

    server = await run_in_db(nd.get_server, server_id)
    own = bool(server) and is_corsia_managed_server(server)
    if own and not await stop_confirmed(server_id):
        log.warning("Model server %s was not removed: its stop could not be confirmed", server_id)
        raise HTTPException(500, detail="Couldn’t stop the model server. Try again.")
    if not await run_in_db(nd.remove_server, server_id):
        raise HTTPException(404, detail="Server not found")
    # A start already past its own check when the row went has spawned by now; later ones are refused.
    if own and not await stop_confirmed(server_id):
        log.warning("Model server %s was removed, but a start beside it could not be stopped", server_id)
    return {"ok": True, "server_id": server_id}


@router.get("/{server_id}/settings")
async def get_daemon_settings(server_id: str):
    server = await run_in_db(nd.get_server, server_id)
    if not server:
        raise HTTPException(404, detail="Server not found")
    cfg = {"server_id": server_id}
    provider_module = for_provider(server["provider"])
    result = await provider_module.get_settings(cfg)
    if not result.get("ok"):
        raise HTTPException(503, detail=result.get("message", "Daemon unreachable"))
    return {k: v for k, v in result.items() if k != "ok"}


async def _managed_server(server_id: str) -> dict:
    """The server row when it is CORSIA's own managed oMLX; the person's own servers are refused."""
    from llm.managed_omlx_binary import is_corsia_managed_server

    server = await run_in_db(nd.get_server, server_id)
    if not server:
        raise HTTPException(404, detail="Server not found")
    if not is_corsia_managed_server(server):
        raise HTTPException(403, detail="Agents manage only CORSIA's built-in local model server")
    return server


def _raise_unless_ok(result: dict) -> dict:
    """A provider's answer without its ok flag, or its failure raised."""
    if not result.get("ok"):
        raise HTTPException(result.get("status", 502), detail=result.get("message", "Request failed"))
    return {k: v for k, v in result.items() if k != "ok"}


class ModelDownload(BaseModel):
    repo_id: str


@router.post("/{server_id}/models/download")
async def download_daemon_model(server_id: str, body: ModelDownload):
    """Have the server download any Hugging Face model by repo id; oMLX's answer carries the task id.

    Follow the task with GET models/download/{task_id}, then refresh the list with
    POST lifecycle/reload and read GET models.
    """
    server = await _managed_server(server_id)
    result = await for_provider(server["provider"]).start_model_download({"server_id": server_id}, body.repo_id)
    emit_product_event(
        "model", "agent_download", properties={"server_id": server_id, "ok": bool(result.get("ok"))},
    )
    return _raise_unless_ok(result)


@router.get("/{server_id}/models/download/{task_id}")
async def read_daemon_model_download(server_id: str, task_id: str):
    """The server's record of one model download: its status and sizes."""
    server = await _managed_server(server_id)
    return _raise_unless_ok(await for_provider(server["provider"]).read_download_task({"server_id": server_id}, task_id))


@router.put("/{server_id}/settings")
async def update_daemon_settings(server_id: str, body: dict, user: dict = Depends(require_user)):
    """Change server-wide settings (flat JSON); read them back with GET settings.

    Only CORSIA's managed server. Change a server-wide setting only while it has no active
    requests (read it first). A cache change unloads every loaded model before oMLX answers
    (``runtime_applied`` then lists ``cache``, with a ``note``); each reloads on its next
    request. A 504 means oMLX got the change but did not answer: read the settings back
    before sending it again. Keys, tokens, passwords, host, port, TLS and oMLX's sign-in
    switches are refused. An agent can turn the cache on or off and size it, and change request,
    memory and sampling settings; a refusal lists the names. Every other setting is the
    person's to change, the cache folder included.
    """
    server = await _managed_server(server_id)
    if not body:
        raise HTTPException(400, detail="Body must be a non-empty JSON object")
    module = for_provider(server["provider"])
    if (reason := module.refused_setting(body)) is not None:
        raise HTTPException(400, detail=reason)
    _require_person_for(module.person_only_setting(body), user, server_id)
    result = await module.save_global_settings({"server_id": server_id}, body)
    emit_product_event(
        "model", "agent_settings", properties={"server_id": server_id, "ok": bool(result.get("ok"))},
    )
    return _raise_unless_ok(result)


@router.get("/{server_id}/models/{model_id:path}/runtime-info")
async def get_daemon_model_runtime_info(
    server_id: str, model_id: str,
):
    server = await run_in_db(nd.get_server, server_id)
    if not server:
        raise HTTPException(404, detail="Server not found")
    cfg = {"server_id": server_id}
    provider_module = for_provider(server["provider"])
    if not hasattr(provider_module, "get_model_runtime_info"):
        raise HTTPException(
            400, detail=f"{server['provider']} doesn't support per-model runtime info",
        )
    result = await provider_module.get_model_runtime_info(cfg, model_id)
    if not result.get("ok"):
        raise HTTPException(404, detail=result.get("message", "Not found"))
    return {k: v for k, v in result.items() if k != "ok"}


@router.get("/{server_id}/models/{model_id:path}/settings")
async def get_daemon_model_settings(server_id: str, model_id: str):
    """One model's saved per-model settings (output cap, idle timeout, pin and the rest): the read of what the PUT below writes."""
    server = await run_in_db(nd.get_server, server_id)
    if not server:
        raise HTTPException(404, detail="Server not found")
    provider_module = for_provider(server["provider"])
    if not hasattr(provider_module, "get_model_settings"):
        raise HTTPException(400, detail=f"{server['provider']} doesn't support per-model settings")
    result = await provider_module.get_model_settings({"server_id": server_id}, model_id)
    if not result.get("ok"):
        status = result.get("status", 502)
        if status in (404, 503):  # an unknown model, or the admin call's own fixed reason
            raise HTTPException(status, detail=result.get("message"))
        log.warning("Could not read model settings: %s", result.get("message"))
        raise HTTPException(502, detail="Couldn’t read this model’s settings. Try again.")
    return {k: v for k, v in result.items() if k != "ok"}


@router.put("/{server_id}/models/{model_id:path}/settings")
async def update_daemon_model_settings(
    server_id: str, model_id: str, body: dict, user: dict = Depends(require_user),
):
    server = await run_in_db(nd.get_server, server_id)
    if not server:
        raise HTTPException(404, detail="Server not found")
    if not isinstance(body, dict) or not body:
        raise HTTPException(400, detail="Body must be a non-empty JSON object")
    cfg = {"server_id": server_id}
    provider_module = for_provider(server["provider"])
    _require_person_for(provider_module.person_only_model_setting(body), user, server_id)
    result = await provider_module.update_model_settings(cfg, model_id, body)
    if not result.get("ok"):
        status = result.get("status", 502)
        log.warning("Could not save model settings: %s", result.get("message"))
        raise HTTPException(status if status < 500 else 502, detail="Couldn’t save this model’s settings. Try again.")
    if "pinned" in body:
        from llm.local_keep_loaded import forget_failure

        forget_failure(server_id, model_id)
        action = "pin" if body["pinned"] else "unpin"
        emit_product_event(
            "model", action,
            properties={
                "provider": server["provider"], "model_id": model_id,
                "server_id": server_id,
            },
        )
    return {k: v for k, v in result.items() if k != "ok"}
