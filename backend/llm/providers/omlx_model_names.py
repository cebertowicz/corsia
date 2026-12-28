"""Whose model an oMLX name points at.

oMLX names a model by the last part of its folder, or a GGUF model by its file, and leaves
the owner out, so two repositories can give the same name. A name is a repository's only when
its files are in the folder that repository downloads into. oMLX has reported that path in every
version CORSIA runs; ``source_repo_id`` is empty for an ordinary download before 0.8.9. Names that
differ only by case count as the same, as they do on a Mac's disk and on Hugging Face.

oMLX can keep a load waiting long after whoever asked for it has gone, and looks the name up again
when the load's turn comes. So an agent may not make a name another model's, or reuse a deleted one
until oMLX or CORSIA next starts: see ``name_taken`` and ``shared_name``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from llm.providers.omlx_endpoints import _TIMEOUT, ADMIN_KEY_NEEDED, OmlxAdminError, _api_base, admin_request
from llm.providers.omlx_lifecycle import read_models_status
from llm.providers.omlx_public_auth import OmlxPublicAuthError, public_headers
from llm.providers.omlx_supervisor import is_restarting

log = logging.getLogger("llm.providers.omlx")

# oMLX ends each Hugging Face read behind this answer itself, so CORSIA limits only reaching oMLX.
_REPOSITORY_WAIT = httpx.Timeout(_TIMEOUT, read=None)
_SPLIT_PART = re.compile(r"-\d+-of-\d+$")
# A projector, an imatrix or a draft head: oMLX names no model after one (``gguf.file_kind`` in 0.8.8 and
# 0.8.9), and unrelated repositories often hold one of the same name.
_HELPER_FILE = re.compile(r"mmproj|imatrix|^dflash-|^mtp-", re.IGNORECASE)

# When a delete of each name was last sent, by server, on the clock behind oMLX's uptime. Kept in memory only:
# oMLX can run on through a restart of CORSIA, and a name deleted before that is free again.
_DELETED: dict[str, dict[str, float]] = {}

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
        cfg, "GET", f"/hf/model-info?repo_id={quote(repo_id, safe='')}", timeout=_REPOSITORY_WAIT,
    )
    if response.status_code == 404:
        raise NoSuchRepository(repo_id)
    payload = response.json() if response.status_code == 200 else None
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list):
        raise NamesUnreadable(f"oMLX could not list the repository's files (HTTP {response.status_code})")
    return _names(repo_id, [str(file.get("name") or "") for file in files if isinstance(file, dict)])


def _folders_named(folder: str, names: set[str]) -> list[str]:
    """What under ``folder`` could give one of ``names``, listed or not: ``owner/repo``, or a file loose in it.

    oMLX looks at the disk again only when a download completes or a model is deleted. Until then it doesn't
    list a model whose download wrote its files and then stopped, or the second of two with one name.
    """
    root, gguf = Path(folder), "*.[gG][gG][uU][fF]"
    found = [file.name for file in root.glob(gguf) if file.is_file() and names & _names(file.name, [file.name])]
    for depth, ggufs in (("[!.]*", [gguf]), ("[!.]*/[!.]*", [gguf, f"*/{gguf}"])):
        for path in root.glob(depth):
            files = [file.relative_to(path).as_posix() for pattern in ggufs for file in path.glob(pattern)]
            if (files or (path / "config.json").is_file()) and names & _names(path.name, files):
                found.append(path.relative_to(root).as_posix())
    return sorted(found)


async def shared_name(cfg: dict, name: str) -> dict[str, Any] | None:
    """Why an agent may not delete ``name``, as ``status`` and ``message``; None when it may.

    With two copies on disk, oMLX picks the one it deletes, and gives the name to the other at once.
    """
    try:
        copies = await asyncio.to_thread(_folders_named, await _download_folder(cfg), {name.casefold()})
    except (httpx.HTTPError, OmlxAdminError, NamesUnreadable, ValueError) as e:
        log.warning("Could not check a model's name before its delete: %s", type(e).__name__)
        return {"status": 503, "message": f"CORSIA couldn't check whether another model is named {name}, so it wasn't deleted. Try again."}
    if len(copies) < 2:
        return None
    return {"status": 403, "message": (
        f"This computer has more than one model named {name} ({', '.join(copies)}), and the local model server chooses "
        "which one a delete removes, so an agent can't delete it. Ask the signed-in person to."
    )}


def note_delete(server_id: str, name: str) -> None:
    """Hold ``name`` back from agents' downloads until the server or CORSIA next starts. Call it before the delete is sent."""
    _DELETED.setdefault(server_id, {})[name.casefold()] = time.time()


async def read_public(client: httpx.AsyncClient, cfg: dict, url: str) -> dict:
    response = await client.get(url, headers=await public_headers(cfg, url=url))
    payload = response.json() if response.status_code == 200 else None
    if not isinstance(payload, dict):
        raise NamesUnreadable(f"oMLX gave no answer (HTTP {response.status_code})")
    return payload


async def started_at(client: httpx.AsyncClient, cfg: dict, api_base: str) -> float:
    """When this server started, or up to a moment before: oMLX rounds its uptime."""
    asked = time.time()
    up = (await read_public(client, cfg, f"{api_base.removesuffix('/v1')}/api/status")).get("uptime_seconds")
    if not isinstance(up, (int, float)):
        raise NamesUnreadable("oMLX gave no uptime")
    return asked - up - 1.0


async def _deleted_since_start(cfg: dict, names: set[str]) -> str | None:
    """One of ``names`` that was deleted since the server started; a start drops every load that was waiting."""
    deleted = {name: at for name, at in _DELETED.get(cfg["server_id"], {}).items() if name in names}
    if not deleted:
        return None
    api_base = _api_base(cfg)
    if not api_base:
        raise NamesUnreadable("the server has no address")
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        started = await started_at(client, cfg, api_base)
    return next((name for name, at in deleted.items() if at >= started), None)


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

    Each name is compared with the models oMLX lists, the downloads under way, the names deleted since the
    server started and the model folders on disk. A repository whose model is already listed is the signed-in
    person's to download again: that replaces the model's files.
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
                "To replace it, the signed-in person deletes it in Settings › Providers. An agent can download it again "
                "after the local model server next starts."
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
        if taken is None:
            # After the list: a model gone from it by now was noted as deleted before that.
            if deleted := await _deleted_since_start(cfg, own):
                return {"status": 403, "message": (
                    f"A model named {deleted} was deleted since the local model server last started, and the server may still "
                    f"have a load of that name waiting, so {repo_id} wasn't downloaded. Try again after the server next "
                    "starts, or use a different model."
                )}
            on_disk = await asyncio.to_thread(_folders_named, folder, own)
            if other := next((path for path in on_disk if path.casefold() != repo_id.casefold()), None):
                return {"status": 403, "message": (
                    f"This computer has files from {other}, whose model would have the same name, and the local model server "
                    f"can't tell the two apart, so {repo_id} wasn't downloaded. Use a different model, or download {other} "
                    "again if it stopped partway."
                )}
    except (httpx.HTTPError, OmlxAdminError, OmlxPublicAuthError, NamesUnreadable, ValueError) as e:
        return _unreadable(e)
    if taken is None:
        return None
    return {"status": 403, "message": (
        f"This computer already has, or is downloading, a model named {taken} from somewhere else, and the local model server "
        f"can't tell two models with one name apart, so {repo_id} wasn't downloaded. Use a different model. If the other one "
        "isn't needed, the signed-in person can delete it in Settings › Providers, and an agent can download this one "
        "after the local model server next starts."
    )}
