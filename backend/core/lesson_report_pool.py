"""The lesson_report tool's read-only report, run in a helper process or on the server as before.

Only where the report runs changes: the helper runs the same stages, on the same
read-only snapshots, and returns the same result. The HTTP adapter is unchanged.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import time
from typing import Any


def report_in_worker(payload: dict[str, Any]) -> dict[str, Any]:
    """Helper side: every report stage in order, with the server path's stage names."""
    from core.lesson_report_access import (
        _collection_counts, collect_corrections, collect_for_identity, render_collection,
    )
    from core.lesson_report_phases import PhaseTimes
    from core.lesson_report_projects import attach_project_ids
    from core.lesson_report_sources import current_sources

    workspace = Path(payload["report_workspace"])
    arguments = payload["arguments"]
    phases = PhaseTimes()
    collection = None
    try:
        with phases.phase("collect"):
            collection = collect_for_identity(workspace=workspace, phases=phases, **arguments)
        with phases.phase("sources"):
            resolved = current_sources(workspace, collection.inputs)
        with phases.phase("correction_join"):
            collection = collect_corrections(collection, resolved[0])
        with phases.phase("render"):
            result = render_collection(collection, workspace, resolved)
        with phases.phase("project_ids"):
            result = attach_project_ids(result, collection.scope.user_id)
    except (ValueError, PermissionError) as exc:
        kind = "PermissionError" if isinstance(exc, PermissionError) else "ValueError"
        return {"refused": {"type": kind, "message": str(exc)},
                "counts": _collection_counts(collection), "stages": dict(phases)}
    return {"ok": {"result": result, "counts": _collection_counts(collection), "stages": dict(phases)}}


async def report_for_tool(**kwargs: Any) -> dict[str, Any]:
    """The tool adapter: a helper when one is free, else ``report_for_identity`` here."""
    from core.lesson_report_access import _log_call, report_for_identity
    from infra import agent_pool_route

    if not agent_pool_route.enabled():
        return await report_for_identity(**kwargs)
    caller = kwargs.get("caller_thread_id")
    arguments = {key: value for key, value in kwargs.items() if key != "workspace"}
    payload = agent_pool_route.target_payload(report_workspace=str(kwargs["workspace"]), arguments=arguments)
    started = time.perf_counter()
    identity = caller if isinstance(caller, str) and caller else "lesson_report"
    try:
        answer = await agent_pool_route.call("lesson_report", payload, agent_id=identity, thread_id=identity)
    except asyncio.CancelledError:
        _log_call(kwargs, {}, "cancelled", time.perf_counter() - started, None, route="pool")
        raise
    if answer is agent_pool_route.FALLBACK:
        return await report_for_identity(**kwargs)
    seconds = time.perf_counter() - started
    if "refused" in answer:
        _log_call(kwargs, answer["stages"], "refused", seconds, None, counts=answer["counts"], route="pool")
        refusal = answer["refused"]
        raise (PermissionError if refusal["type"] == "PermissionError" else ValueError)(refusal["message"])
    body = answer["ok"]
    _log_call(kwargs, body["stages"], "ok", seconds, None, counts=body["counts"], route="pool")
    return body["result"]
