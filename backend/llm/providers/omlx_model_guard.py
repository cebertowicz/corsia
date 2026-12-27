"""Which oMLX models only the signed-in person may load or keep loaded.

The kinds are listed here and nowhere else, for oMLX 0.8.9; read them again when that pin moves.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from llm.providers.omlx_endpoints import _TIMEOUT, OmlxAdminError, OmlxSignInError, _api_base
from llm.providers.omlx_model_names import NamesUnreadable, downloading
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


def pins(body: dict) -> bool:
    """Whether a model settings body keeps the model loaded; turning that off, or clearing it, does not."""
    return any(str(name).casefold() in _PIN_FIELDS and item not in (False, None) for name, item in body.items())


def _is_persons(row: dict) -> bool:
    return (str(row.get("engine_type") or "").casefold() in _PERSON_ENGINES
            or str(row.get("config_model_type") or "").casefold() in _PERSON_TYPES)


async def _unfinished(cfg: dict) -> list[str]:
    """The repositories this server is still downloading. Raises when a server CORSIA runs doesn't say.

    A person's own server may give CORSIA no admin sign-in. An agent can't start a download there, so the
    model's listed type stands.
    """
    try:
        return [*await downloading(cfg), *await downloading(cfg, "ms")]
    except OmlxSignInError:
        from infra.db_async import run_in_db

        if await run_in_db(is_managed_server, cfg.get("server_id")):
            raise
        return []


def _lands_in(row: dict, repo_id: str) -> bool:
    """Whether ``repo_id`` downloads into this model's folder, wherever the download folder is."""
    home = f"/{repo_id}/".casefold()
    return any(home in f"{row.get(field) or ''}/".casefold() for field in ("model_path", "source_path"))


async def person_only_model(cfg: dict, model_id: str) -> dict[str, Any] | None:
    """Why an agent may not load ``model_id`` or keep it loaded, as ``status`` and ``message``; None when it may.

    Reads oMLX's live list, by the exact id its load and settings routes take. A model
    whose kind can't be read is refused too, and so is one still downloading: oMLX resumes a
    download after a restart from the repository as it is then, so the kind can still change.
    """
    api_base = _api_base(cfg)
    if not api_base:
        return {"status": 503, "message": UNREADABLE}
    url = f"{api_base}/models/status"
    try:
        # Before the list: oMLX rebuilds the list in the same step that ends a download.
        unfinished = await _unfinished(cfg)
        headers = await public_headers(cfg, url=url)
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.get(url, headers=headers)
        payload = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, OmlxAdminError, OmlxPublicAuthError, NamesUnreadable, ValueError) as e:
        log.warning("Could not read a model's kind before loading it: %s", type(e).__name__)
        payload = None
    rows = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {"status": 503, "message": UNREADABLE}
    row = next((row for row in rows if isinstance(row, dict) and row.get("id") == model_id), None)
    if row is None:
        return {"status": 404, "message": f"Model not found: {model_id}"}
    if _is_persons(row):
        return {"status": 403, "message": PERSON_ONLY}
    if any(_lands_in(row, repo_id) for repo_id in unfinished):
        return {"status": 403, "message": STILL_DOWNLOADING}
    return None
