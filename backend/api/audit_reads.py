"""Authenticated, caller-owned audit metric reads."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from api.audit_metric_readers import READERS
from api.audit_restart_report import read_restart_report
from api import usage_rollup
from infra import audit_reads as audit_metric_reads
from infra.audit_reads import AuditReadError, read_audit_metric
from infra.auth import require_user
from infra.db_async import run_in_db
from infra.sqlite_deadline import interrupt_at

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("/threads/{thread_id}/metrics/{metric}")
async def audit_metric(
    thread_id: str,
    metric: str,
    since: str | None = Query(None),
    until: str | None = Query(None),
    user: dict = Depends(require_user),
) -> dict:
    """Return one fixed metric within the authenticated user's project scope."""
    if metric in ("agent_hours", "agent_day_levels", "usage_by_kind"):
        usage_rollup.schedule_refresh()
    try:
        if metric == "restart_holds":  # many short reads, not one
            return await read_restart_report(thread_id, user["id"], since=since, until=until)
        # The loop's own timer interrupts the read when the deadline passes, so a read whose
        # steps are slow stops near the deadline instead of running on (#4049). The timeout is
        # read from the module that owns it, so one value governs the read and its timer.
        async with interrupt_at(audit_metric_reads.TIMEOUT_SECONDS) as deadline:
            return await run_in_db(
                lambda: read_audit_metric(
                    thread_id, user["id"], metric, since=since, until=until, readers=READERS,
                    deadline=deadline,
                )
            )
    except AuditReadError as exc:
        status = {
            "scope_denied": 403,
            "invalid_metric": 400,
            "invalid_window": 400,
            "result_limit": 413,
            "timeout": 503,
            "restarting": 503,
            "unavailable": 503,
        }.get(exc.category, 503)
        raise HTTPException(status, {"category": exc.category, "next": exc.detail}) from exc
