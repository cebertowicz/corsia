"""Settings routes for adding and removing a local oMLX model."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException

from api.local_model_guard import require_local_model_host, require_one_copy, require_person_for_settings_download
from infra.auth import require_user_header_only
from infra.db_async import run_in_db
from infra.host_resources import pin_room_bytes
from llm import local_downloads, local_setup_operation
from llm.local_model import (
    OMLX_RECOMMENDER_MIN, LocalModel, PickUnavailable, ask_recommendations, fitting_models, omlx_has_recommender, omlx_sections,
    recommend,
)
from llm.local_setup_auth import omlx_version
from llm.local_setup_gates import host_ram_bytes, local_memory_ok
from llm.local_setup_download import download_dir
from llm.local_setup_disk import download_disk_space
from llm.local_sources import corsia_omlx_server

router = APIRouter(prefix="/api/providers/local", tags=["providers"])
log = logging.getLogger(__name__)
SIGNED_OUT = (
    "Couldn’t delete this model because CORSIA can’t sign in to its local model server. "
    "Open its settings, select Stop and then Start, and try again."
)
UNREADABLE_DISK = "Couldn’t check which models are on this computer."


async def _server() -> dict[str, Any]:
    server = await run_in_db(corsia_omlx_server)
    if server is None:
        raise HTTPException(409, "Local models aren’t set up. Select Set up to continue.")
    if server.get("status") != "online":
        raise HTTPException(409, "CORSIA’s local model server isn’t running. Open its settings and select Start.")
    return server


async def _recommendations() -> tuple[dict[str, Any], dict[str, list[LocalModel]]]:
    if not await asyncio.to_thread(local_memory_ok):
        from llm.local_setup_prepare import NO_LOCAL_MODEL

        return {"state": "low_memory", "message": NO_LOCAL_MODEL, "models": []}, {}
    server = await _server()
    from llm.providers.omlx_lifecycle import read_models_status

    status = await read_models_status({"server_id": server["id"]})
    on_disk = {row["id"] for row in status or [] if isinstance(row, dict) and row.get("id")}
    if status is not None:
        local_downloads.reconcile(on_disk)
    if not omlx_has_recommender(await asyncio.to_thread(omlx_version)):
        return {
            "state": "update_required",
            "message": f"Update oMLX to {OMLX_RECOMMENDER_MIN} or later to add a local model.",
            "models": [],
        }, {}
    if status is None:
        raise HTTPException(503, UNREADABLE_DISK)
    try:
        sections = await ask_recommendations(str(server["id"]))
    except PickUnavailable as exc:
        raise HTTPException(503, "Couldn’t check which models fit this computer.") from exc
    model_dir = await download_dir(str(server["id"]))

    # The Add model sheet judges the Mac's total room, independent of models loaded now.
    room_bytes = pin_room_bytes()
    ordered = fitting_models(sections, room_bytes)

    def model_view(model: LocalModel) -> dict[str, Any]:
        space = download_disk_space(model.download_size_bytes, model_dir, model.repository)
        return {**model.view(), "disk": space, "on_disk": model.model in on_disk}

    views = [model_view(model) for model in ordered]
    section_by_repo = omlx_sections(sections)
    for view in views:
        view["section"] = section_by_repo.get(view["repository"])
    disk_free_bytes = next(
        (item["disk"].get("free_bytes") for item in views if isinstance(item["disk"].get("free_bytes"), int)),
        None,
    )
    by_repository = {view["repository"]: view for view in views}
    recommended = recommend(sections, room_bytes, obtainable=lambda model:
                            by_repository[model.repository]["on_disk"]
                            or by_repository[model.repository]["disk"]["state"] != "insufficient")
    return {
        "state": "ready",
        "models": views,
        "recommended_repository": recommended.repository if recommended is not None else None,
        "memory_gb": round(host_ram_bytes() / 1024**3),
        "memory_in_use_gb": round(sum(int(row.get("estimated_size") or 0) for row in status if isinstance(row, dict) and row.get("loaded") is True) / 1024**3),
        "disk_free_gb": round(disk_free_bytes / 1000**3) if isinstance(disk_free_bytes, int) else None,
    }, sections


@router.get("/recommendations")
async def recommendations(_user: dict = Depends(require_user_header_only)) -> dict[str, Any]:
    require_local_model_host()
    result, _sections = await _recommendations()
    return result


@router.get("/downloads")
async def downloads(_user: dict = Depends(require_user_header_only)) -> list[dict[str, Any]]:
    """Settings' cheap durable download projection; it never calls the recommender."""
    return [download.view() for download in local_downloads.all()]


def _clear_failed_record(model_id: str) -> None:
    record = local_downloads.get(model_id)
    if record is not None and record.status == "failed":
        local_downloads.forget(model_id)


@router.post("/downloads")
async def download_model(body: dict = Body(...), _user: dict = Depends(require_user_header_only)) -> dict[str, Any]:
    require_local_model_host()
    repository = body.get("repository") if isinstance(body, dict) and set(body) == {"repository"} else None
    if not isinstance(repository, str) or not repository:
        raise HTTPException(400, "A recommended model repository is required.")
    require_person_for_settings_download(repository, _user)
    _view, sections = await _recommendations()
    model_id = repository.rsplit("/", 1)[-1]
    model = next((item for rows in sections.values() for item in rows if item.repository == repository), None)
    if model is None:
        _clear_failed_record(model_id)
        raise HTTPException(400, "Couldn't download that model: it isn't in the list for this computer right now. Pick another from the list.")
    server = await _server()
    model_dir = await download_dir(str(server["id"]))
    space = download_disk_space(model.download_size_bytes, model_dir, model.repository)
    if space["state"] == "unknown":
        _clear_failed_record(model_id)
        raise HTTPException(409, "Couldn't check free disk space. Try again.")
    if space["state"] == "insufficient":
        _clear_failed_record(model_id)
        raise HTTPException(409, "This computer does not have enough free disk space. Pick another from the list.")
    operation = local_setup_operation.read()
    if operation is not None and operation.in_flight and operation.model is not None and operation.model.model != model_id:
        raise HTTPException(409, f"{operation.model.display_name} is already downloading.")
    from llm.local_setup_flow import begin_settings_download

    return await begin_settings_download(model)


async def _listed_models(server_id: str) -> set[str] | None:
    """Every model id oMLX lists now, or None when its list can't be read."""
    from llm.providers.omlx_endpoints import OmlxAdminError, admin_request
    try:
        response = await admin_request({"server_id": server_id}, "GET", "/models", timeout=15.0)
        payload = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, OmlxAdminError, ValueError) as exc:
        log.warning("couldn't read oMLX's model list after a delete: %r", exc)
        return None
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        log.warning("oMLX gave no model list after a delete: HTTP %s", response.status_code)
        return None
    return {str(row["id"]) for row in models if isinstance(row, dict) and row.get("id")}


@router.delete("/downloads/{model_id:path}")
async def delete_download(model_id: str, _user: dict = Depends(require_user_header_only)) -> dict[str, Any]:
    # oMLX identifies models by the final repository segment (LocalModel.model).
    # local_downloads is only CORSIA's Settings metadata, not a registry of all
    # models that oMLX has downloaded.
    model_id = model_id.rsplit("/", 1)[-1]
    operation = local_setup_operation.read()
    if operation is not None and operation.in_flight and operation.model is not None and operation.model.model == model_id:
        raise HTTPException(409, "Couldn't delete this model while it is downloading. Cancel the download first, then try again.")
    from llm.local_model import set_up_model
    setup = set_up_model()
    if setup is not None and setup.model == model_id:
        raise HTTPException(409, "Couldn't delete this model: CORSIA keeps it to run when no other model is available.")
    server = await _server()
    from llm.providers.omlx_lifecycle import list_loaded, read_models_status
    loaded = await list_loaded({"server_id": server["id"]})
    if any(row.get("identifier") == model_id for row in loaded):
        raise HTTPException(409, "Couldn't delete this model while it is loaded. Unload it first, then try again.")
    # An unreadable status is not "not on disk": forgetting the record then would report a delete that never ran.
    status = await read_models_status({"server_id": server["id"]})
    if status is None:
        raise HTTPException(503, UNREADABLE_DISK)
    if not any(isinstance(row, dict) and row.get("id") == model_id and row.get("loaded") is False for row in status):
        if local_downloads.get(model_id) is not None:
            local_downloads.forget(model_id)
            from infra.state.ws import notify_models_changed

            notify_models_changed()
            return {"ok": True}
        raise HTTPException(404, "Couldn't find this local model download. Refresh the list and try again.")
    await require_one_copy(str(server["id"]), model_id, _user)
    downloaded = local_downloads.get(model_id)
    from llm.providers.omlx_endpoints import OmlxAdminError, OmlxSignInError, admin_request, path_name
    from llm.providers.omlx_model_names import note_delete
    note_delete(str(server["id"]), model_id)
    try:
        response = await admin_request({"server_id": server["id"]}, "DELETE", f"/hf/models/{path_name(model_id)}", timeout=30.0)
        answered = True
    except OmlxAdminError as exc:  # raised before the delete is sent
        log.warning("couldn't ask oMLX to delete %s: %s", model_id, exc)
        generic = "Couldn't delete this local model download. Try again."
        raise HTTPException(502, SIGNED_OUT if isinstance(exc, OmlxSignInError) else generic) from exc
    except httpx.HTTPError as exc:
        log.warning("oMLX gave no answer to deleting %s: %s", model_id, type(exc).__name__)
        answered = False
    if answered and response.status_code != 200:
        raise HTTPException(502, "Couldn't delete this local model download. Try again.")
    listed = await _listed_models(str(server["id"]))
    if not answered and (listed is None or model_id in listed):
        raise HTTPException(502, "Couldn't confirm the local model was deleted. Refresh the list and try again.")
    if listed is not None and model_id in listed:
        raise HTTPException(502, "Couldn't delete this local model download. Try again.")
    # The model is gone, but a check can have marked oMLX offline meanwhile: it answers
    # nothing while it removes a large folder. Only a list it has just given proves it is
    # back. If the refresh fails, the next check that reaches it reads its list again.
    from llm.catalog_network_models import discover_network_models
    from llm.local_settings_download import note_reachable
    from llm.server_observation import record_discovery
    if listed is not None:
        await note_reachable(str(server["id"]))
    record_discovery(str(server["id"]), await discover_network_models(str(server["id"])))
    if downloaded is not None:
        local_downloads.forget(model_id)
    from llm.local_setup import _emit
    from infra.state.ws import notify_models_changed

    _emit("deleted", kind="settings", model=model_id)
    notify_models_changed()
    return {"ok": True}
