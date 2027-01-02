"""Read-only server operations a pool worker runs on the parent's resolved target.

These include agent tool bodies and warm fork-boundary projection.

Each returns a dict answer. ``{"declined": ...}`` is an expected case the
server's own path decides (it reproduces the same refusal there); an unexpected
exception becomes ``{"fallback": ...}``, which the server reports once and then
runs its own path; nothing here writes the main database, because
every connection this worker opens is the bulk lane's: main-database writes are
refused at prepare and only TEMP tables may be written.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _bind_target(payload: dict[str, Any]) -> None:
    # Configuration may resolve on first import; never allow a bootstrap fallback.
    os.environ["CORSIA_WORKSPACE"] = payload["workspace"]
    os.environ["CORSIA_STATE_DIR"] = payload["state_root"]
    from infra import config, database
    from infra.db_connection import mark_thread_lane, thread_lane

    target = Path(payload["db_path"])
    if not target.is_absolute():
        raise ValueError("database target must be absolute")
    if Path(config.WORKSPACE).resolve() != Path(payload["workspace"]).resolve():
        raise ValueError("worker workspace differs from the parent's")
    if thread_lane() not in (None, "bulk"):
        raise ValueError("worker thread is bound to another lane")
    mark_thread_lane("bulk")
    if str(database.DB_PATH) != str(target):
        database.close_thread_db()
        database.DB_PATH = target


def _shared_write_scan(payload: dict[str, Any]) -> dict[str, Any]:
    from infra.database import get_db
    from registry.shared_write_errors import DurableWritePolicyError, ThreadUnavailableError
    from tools.shared_write_detection import scan_named_changes

    db = get_db()
    try:
        _, changed = scan_named_changes(
            db, workspace=Path(payload["workspace"]), thread_id=payload["thread_id"],
            project_id=payload["project_id"], command=payload["command"],
            started_at_ns=payload["started_at_ns"], cwd=payload["cwd"],
        )
    except (ThreadUnavailableError, DurableWritePolicyError):
        return {"declined": "scope refused"}
    finally:
        db.close()
    return {"ok": {"changed": [str(path) for path in changed]}}


def _lesson_report(payload: dict[str, Any]) -> dict[str, Any]:
    from core.lesson_report_pool import report_in_worker

    return report_in_worker(payload)


def _agent_kpis(payload: dict[str, Any]) -> dict[str, Any]:
    from tools.measures import own_kpis_in_worker

    return own_kpis_in_worker(payload)


def _warm_boundary(payload: dict[str, Any]) -> dict[str, Any]:
    from dataclasses import asdict
    from types import SimpleNamespace
    from core.fork_render import _durable_warm_boundary

    cut = payload["boundary"]
    boundary = None if cut is None else SimpleNamespace(**cut)
    result = _durable_warm_boundary(payload["thread_id"], boundary, payload["harness"])
    return {"boundary": None if result is None else asdict(result)}


_OPERATIONS = {
    "shared_write_scan": _shared_write_scan,
    "lesson_report": _lesson_report,
    "agent_kpis": _agent_kpis,
    "warm_boundary": _warm_boundary,
}


def run(operation: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"fallback": "invalid payload"}
    try:
        _bind_target(payload)
        return _OPERATIONS[operation](payload)
    except Exception as exc:  # the server runs its own path and reports there
        return {"fallback": f"{type(exc).__name__}: {exc}"}
