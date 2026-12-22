"""The lesson_report tool's read-only report, run in a helper process or on the server as before.

Only where the report runs changes: the helper runs the same stages, on the same
read-only snapshots, and returns the same result. The HTTP adapter is unchanged.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import time
from threading import Event
from typing import Any


async def _inline(fn, /, *args, **kwargs):
    return fn(*args, **kwargs)


def report_in_worker(payload: dict[str, Any]) -> dict[str, Any]:
    """Helper side: the server's own ``run_report_stages``, with each stage run inline."""
    from core.lesson_report_access import _collection_counts, run_report_stages
    from core.lesson_report_phases import PhaseTimes

    kwargs = {**payload["arguments"], "workspace": Path(payload["report_workspace"])}
    phases = PhaseTimes()
    collected: list = []
    try:
        result = asyncio.run(run_report_stages(kwargs, phases, collected, run_db=_inline, run_cpu=_inline))
    except (ValueError, PermissionError) as exc:
        kind = "PermissionError" if isinstance(exc, PermissionError) else "ValueError"
        return {"refused": {"type": kind, "message": str(exc)},
                "counts": _collection_counts(collected[-1] if collected else None), "stages": dict(phases)}
    return {"ok": {"result": result, "counts": _collection_counts(collected[-1]), "stages": dict(phases)}}


async def _server_report(**kwargs: Any) -> dict[str, Any]:
    """``report_for_identity`` here, interrupted the moment its caller gives up.

    ``db_async._run_shielded`` waits for a running DB worker before it lets a
    cancellation through, so an event set after a plain await only fires once the
    slow query has already ended. Running the report as its own task lets the
    fallback set the event while the query still runs; the caller still sees its
    own ``CancelledError``, and the task's end (its one call log) is awaited here.
    """
    from core.lesson_report_access import report_for_identity
    cancellation = Event()
    report = asyncio.create_task(report_for_identity(cancellation_event=cancellation, **kwargs))
    try:
        return await asyncio.shield(report)
    except asyncio.CancelledError:
        cancellation.set()
        while not report.done():
            try:
                await asyncio.shield(report)
            except asyncio.CancelledError:
                # Repeated cancellation still cannot abandon the running task.
                continue
            except BaseException:
                # The caller's cancellation stays the visible end.
                break
        if not report.cancelled():
            try:
                report.result()
            except BaseException:
                # Consumed so the task's own end cannot surface later as an
                # unobserved exception; the cancellation remains the outcome.
                pass
        raise


async def report_for_tool(**kwargs: Any) -> dict[str, Any]:
    """The tool adapter: a helper when one is free, else ``report_for_identity`` here."""
    from core.lesson_report_access import _log_call
    from infra import agent_pool_route

    if not agent_pool_route.enabled():
        return await _server_report(**kwargs)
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
        return await _server_report(**kwargs)
    seconds = time.perf_counter() - started
    if "refused" in answer:
        _log_call(kwargs, answer["stages"], "refused", seconds, None, counts=answer["counts"], route="pool")
        refusal = answer["refused"]
        raise (PermissionError if refusal["type"] == "PermissionError" else ValueError)(refusal["message"])
    body = answer["ok"]
    _log_call(kwargs, body["stages"], "ok", seconds, None, counts=body["counts"], route="pool")
    return body["result"]
