"""Which oMLX models only the signed-in person may load or keep loaded.

The kinds are listed here and nowhere else, for oMLX 0.8.9; read them again when that pin moves.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from llm.providers.omlx_endpoints import _TIMEOUT, OmlxAdminError, OmlxSignInError, _api_base
from llm.providers.omlx_model_names import NamesUnreadable, download_tasks, under_way
from llm.providers.omlx_public_auth import OmlxPublicAuthError, public_headers
from llm.providers.omlx_supervisor_config import is_managed_server

log = logging.getLogger("llm.providers.omlx")

# How oMLX runs the model, and the type the model's own config.json gives. Some speech
# models give no type of their own, and oMLX lists no engine of its own for the others.
_PERSON_ENGINES = {"audio_stt", "audio_tts", "audio_sts"}
_PERSON_TYPES = {
    "bailing_moe_v3_vl", "embedding_gemma2", "got", "inkling", "inkling2", "inkling2_loop", "inkling_mm_model",
    "muse_spark",
}
_PIN_FIELDS = {"pinned", "is_pinned"}

PERSON_ONLY = (
    "Only the signed-in person can load this kind of model or keep it loaded, in Settings › Providers. "
    "An agent can load most other models."
)
UNREADABLE = "CORSIA couldn't read what kind of model this is, so it wasn't loaded. Try again."
STILL_DOWNLOADING = (
    "This model is still downloading, so an agent can't load it or keep it loaded yet. Try again when the download finishes."
)
FILES_CHANGED = (
    "A download changed this model's files after the model server listed it, so an agent can't load it or keep it "
    "loaded until the model server next starts. The signed-in person can load it now, in Settings › Providers."
)


def pins(body: dict) -> bool:
    """Whether a model settings body keeps the model loaded; turning that off, or clearing it, does not."""
    return any(str(name).casefold() in _PIN_FIELDS and item not in (False, None) for name, item in body.items())


def _is_persons(row: dict) -> bool:
    return (str(row.get("engine_type") or "").casefold() in _PERSON_ENGINES
            or str(row.get("config_model_type") or "").casefold() in _PERSON_TYPES)


async def _is_managed(cfg: dict) -> bool:
    from infra.db_async import run_in_db

    return await run_in_db(is_managed_server, cfg.get("server_id"))


async def _downloads(cfg: dict) -> list[list[dict]]:
    """This server's downloads, one list for each source. Raises when a server CORSIA runs doesn't say.

    A person's own server may give CORSIA no admin sign-in. An agent can't start a download there, so the
    model's listed type stands.
    """
    try:
        return [await download_tasks(cfg), await download_tasks(cfg, "ms")]
    except OmlxSignInError:
        if await _is_managed(cfg):
            raise
        return []


async def _read(client: httpx.AsyncClient, cfg: dict, url: str) -> dict:
    response = await client.get(url, headers=await public_headers(cfg, url=url))
    payload = response.json() if response.status_code == 200 else None
    if not isinstance(payload, dict):
        raise NamesUnreadable(f"oMLX gave no answer (HTTP {response.status_code})")
    return payload


async def _started_at(client: httpx.AsyncClient, cfg: dict, api_base: str) -> float:
    """When this server started, or up to a moment before; it lists every model from disk as it starts."""
    asked = time.time()
    up = (await _read(client, cfg, f"{api_base.removesuffix('/v1')}/api/status")).get("uptime_seconds")
    if not isinstance(up, (int, float)):
        raise NamesUnreadable("oMLX gave no uptime")
    return asked - up - 1.0


def _lands_in(row: dict, repo_id: str) -> bool:
    """Whether ``repo_id`` downloads into this model's folder, wherever the download folder is."""
    home = f"/{repo_id}/".casefold()
    return any(home in f"{row.get(field) or ''}/".casefold() for field in ("model_path", "source_path"))


def _held_by_download(row: dict, downloads: list[list[dict]], started: float) -> str | None:
    """Why a download into this model's folder holds the model back, or None.

    oMLX lists a model again when a download completes, not when one fails or is cancelled. Its record keeps
    those across restarts, so one that ran before this start doesn't count.
    """
    for tasks in downloads:
        here = [task for task in tasks if _lands_in(row, str(task.get("repo_id") or ""))]
        if any(under_way(task) for task in here):
            return STILL_DOWNLOADING
        ran = [task for task in here if (task.get("started_at") or 0.0) >= started]
        if ran and max(ran, key=lambda task: task["started_at"]).get("status") != "completed":
            return FILES_CHANGED
    return None


def _type_on_disk(row: dict) -> str:
    """The type in the model's own config.json, on this computer. Raises when it can't be read."""
    config = json.loads((Path(row["model_path"]) / "config.json").read_text())
    if not isinstance(config, dict):
        raise ValueError("config.json holds no settings")
    return str(config.get("model_type") or "")


async def person_only_model(cfg: dict, model_id: str) -> dict[str, Any] | None:
    """Why an agent may not load ``model_id`` or keep it loaded, as ``status`` and ``message``; None when it may.

    Reads oMLX's live list, by the exact id its load and settings routes take. A model
    whose kind can't be read is refused too, and so is one whose files a download is changing, or changed
    since oMLX listed it: the repository can hold another kind of model by then.
    """
    unreadable = {"status": 503, "message": UNREADABLE}
    api_base = _api_base(cfg)
    if not api_base:
        return unreadable
    try:
        # Before the list: oMLX rebuilds the list in the same step that ends a download.
        downloads = await _downloads(cfg)
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            started = await _started_at(client, cfg, api_base) if any(downloads) else 0.0
            rows = (await _read(client, cfg, f"{api_base}/models/status")).get("models")
        if not isinstance(rows, list):
            return unreadable
        row = next((row for row in rows if isinstance(row, dict) and row.get("id") == model_id), None)
        if row is None:
            return {"status": 404, "message": f"Model not found: {model_id}"}
        if _is_persons(row):
            return {"status": 403, "message": PERSON_ONLY}
        if held := _held_by_download(row, downloads, started):
            return {"status": 403, "message": held}
        # oMLX keeps what it listed for a model that is loaded while its download completes.
        listed = str(row.get("config_model_type") or "")
        if await _is_managed(cfg) and await asyncio.to_thread(_type_on_disk, row) != listed:
            return {"status": 403, "message": FILES_CHANGED}
    except (httpx.HTTPError, OmlxAdminError, OmlxPublicAuthError, NamesUnreadable, OSError, KeyError, TypeError, ValueError) as e:
        log.warning("Could not read a model's kind before loading it: %s", type(e).__name__)
        return unreadable
    return None
