"""oMLX download-task discovery and polling for local setup."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Callable

from llm import local_setup_operation
from llm.local_model import LocalModel
from llm.local_profiles import format_size
from llm.local_setup_results import DownloadProgress, task_from_payload

log = logging.getLogger(__name__)

DOWNLOAD_WAIT_SECONDS = 60 * 60
DOWNLOAD_POLL_SECONDS = 2.0
DOWNLOAD_BACKGROUND_POLL_SECONDS = 30.0
DOWNLOAD_FOLLOW_SECONDS = 24 * 60 * 60
_ACTIVE = frozenset({"pending", "downloading"})
_COMPLETED = frozenset({"completed", "complete", "success", "succeeded"})
_ENDED_UNFINISHED = frozenset({"failed", "error", "cancelled", "canceled"})


class StillDownloading(Exception):
    """The download outlived what CORSIA follows; oMLX is still running it."""


async def wait_for_download(
    server_id: str,
    progress: Callable[[str], None],
    model: LocalModel,
    *,
    record_task: Callable[[LocalModel, str], None],
    on_progress: Callable[[int | None, bool, int | None], None],
    wait_seconds: float = DOWNLOAD_WAIT_SECONDS,
    poll_seconds: float = DOWNLOAD_POLL_SECONDS,
    background_poll_seconds: float = DOWNLOAD_BACKGROUND_POLL_SECONDS,
    follow_seconds: float = DOWNLOAD_FOLLOW_SECONDS,
) -> None:
    """Request one persisted HF task and follow it without duplicating requests."""
    from llm.local_model_load import seat_lock
    from llm.providers.omlx_endpoints import admin_request

    cfg = {"server_id": server_id}
    operation = local_setup_operation.read()
    task_id = operation.task_id if operation and operation.repository == model.repository else None
    if task_id is None:
        async with seat_lock(server_id):  # never between an agent's name check and the download it starts
            response = await admin_request(
                cfg, "POST", "/hf/download", json={"repo_id": model.repository, "hf_token": ""}, timeout=15.0,
            )
        if response.status_code not in (200, 201, 202):
            raise RuntimeError(f"oMLX could not start the model download (HTTP {response.status_code}).")
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("success"):
            raise RuntimeError("oMLX did not accept the model download request.")
        task = payload.get("task")
        task_id = task.get("task_id") if isinstance(task, dict) else None
        if not isinstance(task_id, str) or not task_id:
            raise RuntimeError("oMLX did not return a download task id.")
        record_task(model, task_id)

    started = time.monotonic()
    tracker = DownloadProgress(started)
    following = False
    while True:
        tasks_response = await admin_request(cfg, "GET", "/hf/tasks", timeout=15.0)
        if tasks_response.status_code != 200:
            raise RuntimeError("oMLX could not read download progress.")
        task = task_from_payload(tasks_response.json(), task_id)
        if task is None:
            raise RuntimeError(f"oMLX no longer reports the {model.display_name} download task.")
        status = str(task.get("status") or "").lower()
        observed_at = time.monotonic()
        tracker.observe(task.get("downloaded_size"), task.get("total_size"), observed_at)
        downloaded, total = task.get("downloaded_size"), task.get("total_size")
        on_progress(tracker.eta_seconds, tracker.stalled, DownloadProgress.percent(downloaded, total))
        shown = tracker.due(downloaded, total, observed_at)
        if shown is not None:
            progress(f"Downloading {model.model} ({format_size(model.download_size_bytes)}, {shown}%)")
        if status in _COMPLETED:
            return
        if status in _ENDED_UNFINISHED:
            raise RuntimeError(str(task.get("error") or "The oMLX download task failed."))
        elapsed = time.monotonic() - started
        if elapsed >= follow_seconds:
            raise StillDownloading()
        if elapsed >= wait_seconds and not following:
            following = True
            progress(f"Still downloading {model.model}; it will finish in the background")
        await asyncio.sleep(
            background_poll_seconds if following else poll_seconds,
        )


async def ended_unfinished(server_id: str, task_id: str) -> bool:
    """Whether oMLX says this task ended without a finished model; False when it doesn't say."""
    from llm.providers.omlx_endpoints import admin_request

    response = await admin_request({"server_id": server_id}, "GET", "/hf/tasks", timeout=15.0)
    task = task_from_payload(response.json(), task_id) if response.status_code == 200 else None
    return task is not None and str(task.get("status") or "").lower() in _ENDED_UNFINISHED


async def being_downloaded(server_id: str, repository: str) -> bool | None:
    """Whether oMLX says it is downloading ``repository`` now; None when it doesn't say.

    Letter case doesn't count: oMLX takes names that differ only in it for one model, and so does a Mac's disk.
    """
    from llm.providers.omlx_endpoints import admin_request

    try:
        response = await admin_request({"server_id": server_id}, "GET", "/hf/tasks", timeout=15.0)
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}")
        tasks = response.json()["tasks"]
        return any(task["repo_id"].casefold() == repository.casefold() and task["status"] in _ACTIVE for task in tasks)
    except Exception:  # noqa: BLE001 - whatever went wrong, the answer is not known
        log.info("oMLX didn't say what it is downloading", exc_info=True)
        return None


async def download_dir(server_id: str) -> Path | None:
    """Return the model directory oMLX reports, or None when it cannot be read."""
    from llm.providers.omlx_settings import get_settings

    settings = (await get_settings({"server_id": server_id})).get("settings")
    model = settings.get("model") if isinstance(settings, dict) else None
    path = model.get("model_dir") if isinstance(model, dict) else None
    return Path(path) if isinstance(path, str) and path else None
