"""CORSIA's managed oMLX model downloads through its admin route, for any Hugging Face repository.

The request and its 15 s bound are those of the Add model download in
``llm/local_setup_download.py``; 15 s is for oMLX answering one small admin call on the same
Mac. Each call reads one server row and makes one oMLX admin request; the task read takes
oMLX's task list, which holds only this install's downloads.
"""

from __future__ import annotations

from typing import Any

from llm.local_setup_results import task_from_payload
from llm.providers.omlx_endpoints import ADMIN_KEY_NEEDED, admin_request


def _unreachable(error: Exception) -> dict[str, Any]:
    message = str(error) if str(error) == ADMIN_KEY_NEEDED else "oMLX is unreachable"
    return {"ok": False, "status": 503, "message": message}


async def start_model_download(cfg: dict, repo_id: str) -> dict[str, Any]:
    """Ask oMLX to download ``repo_id``; its own answer (success flag and task) comes back."""
    try:
        response = await admin_request(
            cfg, "POST", "/hf/download", json={"repo_id": repo_id, "hf_token": ""}, timeout=15.0,
        )
    except Exception as e:
        return _unreachable(e)
    if response.status_code not in (200, 201, 202):
        return {"ok": False, "status": 502,
                "message": f"oMLX could not start the download (oMLX HTTP {response.status_code})"}
    try:
        payload = response.json()
    except ValueError:
        payload = None
    task = payload.get("task") if isinstance(payload, dict) else None
    task_id = task.get("task_id") if isinstance(task, dict) else None
    if not isinstance(payload, dict) or not payload.get("success") or not isinstance(task_id, str) or not task_id:
        return {"ok": False, "status": 502, "message": "oMLX did not accept the download request"}
    return {"ok": True, **payload}


async def read_download_task(cfg: dict, task_id: str) -> dict[str, Any]:
    """oMLX's record of one download task: its status and sizes."""
    try:
        response = await admin_request(cfg, "GET", "/hf/tasks", timeout=15.0)
    except Exception as e:
        return _unreachable(e)
    if response.status_code != 200:
        return {"ok": False, "status": 502, "message": f"oMLX could not read downloads (oMLX HTTP {response.status_code})"}
    try:
        task = task_from_payload(response.json(), task_id)
    except ValueError:
        task = None
    if task is None:
        return {"ok": False, "status": 404, "message": "oMLX has no download with that id"}
    return {"ok": True, "task": task}
