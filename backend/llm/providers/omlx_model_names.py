"""Whose model an oMLX name points at.

oMLX names a model by the last part of its folder, or a GGUF model by its file, and leaves
the owner out, so two repositories can give the same name. A name is a repository's only when
its files are in the folder that repository downloads into. oMLX has reported that path in every version CORSIA runs; ``source_repo_id`` is empty
for an ordinary download before 0.8.9. Names that differ only by case count as the same,
as they do on a Mac's disk and on Hugging Face.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from llm.providers.omlx_endpoints import ADMIN_KEY_NEEDED, OmlxAdminError, admin_request
from llm.providers.omlx_lifecycle import read_models_status
from llm.providers.omlx_supervisor import is_restarting

log = logging.getLogger("llm.providers.omlx")

# oMLX bounds each of the two Hugging Face reads behind this answer at 10 s.
_REPOSITORY_TIMEOUT = 25.0
_SPLIT_PART = re.compile(r"-\d+-of-\d+$")
# A projector, an imatrix or a draft head: oMLX names no model after one (``gguf.file_kind`` in 0.8.8 and
# 0.8.9), and unrelated repositories often hold one of the same name.
_HELPER_FILE = re.compile(r"mmproj|imatrix|^dflash-|^mtp-", re.IGNORECASE)

UNREADABLE = "CORSIA couldn't check whether this model's name is already in use, so it wasn't downloaded. Try again."


class NamesUnreadable(RuntimeError):
    """oMLX did not say which models it has, or where they are."""


class NoSuchRepository(RuntimeError):
    """Hugging Face has no repository of that name that this computer can read."""


async def _download_folder(cfg: dict) -> str:
    response = await admin_request(cfg, "GET", "/global-settings", timeout=15.0)
    settings = response.json() if response.status_code == 200 else None
    model = settings.get("model") if isinstance(settings, dict) else None
    folder = model.get("model_dir") if isinstance(model, dict) else None
    if not isinstance(folder, str) or not folder:
        raise NamesUnreadable("oMLX gave no download folder")
    return folder.rstrip("/")


async def _listed(cfg: dict) -> list[dict]:
    rows = await read_models_status(cfg)
    if rows is None:
        raise NamesUnreadable("oMLX's model list could not be read")
    return [row for row in rows if isinstance(row, dict)]


def _is_from(row: dict, repo_id: str, folder: str) -> bool:
    if str(row.get("source_repo_id") or "").casefold() == repo_id.casefold():
        return True
    # A GGUF model's own path is a folder oMLX makes for it; source_path is the file that was downloaded.
    path = str(row.get("source_path") or row.get("model_path") or "")
    home = f"{folder}/{repo_id}".casefold()
    return path.casefold() == home or path.casefold().startswith(f"{home}/")


async def held_by_another(cfg: dict, name: str, repo_id: str) -> bool:
    """Whether oMLX's ``name`` is a model from somewhere other than ``repo_id``. Raises ``NamesUnreadable``.

    A name oMLX does not list is held by nobody.
    """
    folder = await _download_folder(cfg)
    return any(row.get("id") == name and not _is_from(row, repo_id, folder) for row in await _listed(cfg))


def _names(repo_id: str, files: list[str]) -> set[str]:
    """Every name oMLX could give what ``repo_id`` holds, lower-cased."""
    names = {repo_id.rsplit("/", 1)[-1]}
    for file in files:
        folder, _, base = file.rpartition("/")
        if base.casefold().endswith(".gguf") and not _HELPER_FILE.search(base):
            stem = base[: -len(".gguf")]
            whole = _SPLIT_PART.sub("", stem)
            names |= {stem, whole, f"{whole}-{folder}"}
    return {name.casefold() for name in names}


async def _repository_names(cfg: dict, repo_id: str) -> set[str]:
    response = await admin_request(
        cfg, "GET", f"/hf/model-info?repo_id={quote(repo_id, safe='')}", timeout=_REPOSITORY_TIMEOUT,
    )
    if response.status_code == 404:
        raise NoSuchRepository(repo_id)
    payload = response.json() if response.status_code == 200 else None
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list):
        raise NamesUnreadable(f"oMLX could not list the repository's files (HTTP {response.status_code})")
    return _names(repo_id, [str(file.get("name") or "") for file in files if isinstance(file, dict)])


def under_way(task: dict) -> bool:
    """Whether a download is waiting or running."""
    return str(task.get("status") or "").casefold() in {"pending", "downloading"}


async def download_tasks(cfg: dict, source: str = "hf") -> list[dict]:
    """oMLX's downloads from Hugging Face (``hf``) or ModelScope (``ms``), with the ended ones it still records.

    oMLX answers 503 for ModelScope when its optional package isn't installed: nothing downloads from there.
    """
    response = await admin_request(cfg, "GET", f"/{source}/tasks", timeout=15.0)
    if source == "ms" and response.status_code in {404, 503}:
        return []
    payload = response.json() if response.status_code == 200 else None
    tasks = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        raise NamesUnreadable("oMLX's downloads could not be read")
    return [task for task in tasks if isinstance(task, dict)]


def _unreadable(e: Exception) -> dict[str, Any]:
    log.warning("Could not check a model's name before its download: %s", type(e).__name__)
    return {"status": 503, "message": ADMIN_KEY_NEEDED if str(e) == ADMIN_KEY_NEEDED else UNREADABLE}


async def look_up_names(cfg: dict, repo_ids: list[str], names: dict[str, set[str]]) -> dict[str, Any] | None:
    """Add to ``names`` every name each repository's models could get; a refusal when one can't be read.

    This asks Hugging Face, so it can take a while: hold no lock around it.
    """
    try:
        for repo_id in repo_ids:
            names[repo_id.casefold()] = await _repository_names(cfg, repo_id)
    except NoSuchRepository as e:
        return {"status": 404, "message": f"Hugging Face has no repository named {e} that this computer can read."}
    except (httpx.HTTPError, OmlxAdminError, NamesUnreadable, ValueError) as e:
        return _unreadable(e)
    return None


async def name_taken(cfg: dict, repo_id: str, names: dict[str, set[str]]) -> dict[str, Any] | None:
    """Why an agent may not download ``repo_id``, as ``status`` and ``message``; None when it may.

    ``names`` holds what ``look_up_names`` has read so far. When a repository this answer needs is not in
    it, the answer is ``look_up``, those repositories, and nothing is decided yet.

    Each name is compared with the models oMLX lists and with the downloads under way. A repository whose
    model is already listed is the signed-in person's to download again: that replaces the model's files.
    An agent can retry a download that stopped partway only while oMLX lists no model from it; oMLX can list
    one with files missing, and the person deletes that copy first.
    While CORSIA restarts the server, nothing may take a name: it loads again, by name, what was loaded before.
    """
    repo_id = repo_id.strip()
    if is_restarting(cfg["server_id"]):
        return {"status": 403, "message": (
            f"The local model server is restarting, so {repo_id} wasn't downloaded. Try again when it has restarted."
        )}
    try:
        folder = await _download_folder(cfg)
        listed = await _listed(cfg)
        if any(_is_from(row, repo_id, folder) for row in listed):
            return {"status": 403, "message": (
                f"This computer already has {repo_id}, or part of it, so it wasn't downloaded again. "
                "To replace it, ask the signed-in person to delete it in Settings › Providers first."
            )}
        own = names.get(repo_id.casefold())
        if own is None:
            return {"look_up": [repo_id]}
        taken = next((str(row["id"]) for row in listed if str(row.get("id") or "").casefold() in own), None)
        if taken is None:
            running = {str(task.get("repo_id") or "") for task in await download_tasks(cfg) if under_way(task)}
            others = {other for other in running if other.casefold() != repo_id.casefold()}
            if unknown := sorted(other for other in others if other.casefold() not in names):
                return {"look_up": unknown}
            taken = min((name for other in others for name in own & names[other.casefold()]), default=None)
    except (httpx.HTTPError, OmlxAdminError, NamesUnreadable, ValueError) as e:
        return _unreadable(e)
    if taken is None:
        return None
    return {"status": 403, "message": (
        f"This computer already has, or is downloading, a model named {taken} from somewhere else, and the local model server "
        f"can't tell two models with one name apart, so {repo_id} wasn't downloaded. Use a different model, "
        "or ask the signed-in person to delete that one in Settings › Providers first."
    )}
