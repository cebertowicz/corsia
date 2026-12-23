"""Run the restart_holds report as many short reads, one report at a time.

The ``audit_read`` tool and the HTTP route both call :func:`read_restart_report`. Each piece
is its own job on the bulk lane with its own connection, so between pieces the report holds
no worker and no database snapshot, and other report scans take their turn. Every piece goes
through ``infra.audit_reads``, which checks again that the caller may read this project.

The read deadline cuts each piece, except while the disk itself holds up one page: SQLite
cannot be interrupted inside a file read. On a heavily loaded Mac a piece was held up for as
long as 6 s with almost no CPU used, and one plain 4 KB file read, without SQLite, for 2 s.
"""

from __future__ import annotations

import asyncio
import time

from api.audit_restart_holds import RestartHolds
from infra import audit_reads
from infra.audit_reads import AuditReadError
from infra.db_async import run_bulk, run_read
from infra.drain import is_draining
from infra.sqlite_deadline import Deadline, interrupt_at

METRIC = "restart_holds"

#: One report at a time across the install; a second caller waits here for its turn.
_one_at_a_time = asyncio.Lock()


async def read_restart_report(thread_id: str, user_id: str | None, *,
                              since: str | None, until: str | None) -> dict:
    """The finished report, or an :class:`AuditReadError` saying why there is none."""
    cost = {"pieces": 0, "read_ms": 0, "longest_piece_ms": 0}
    with audit_reads.counted_audit_read(METRIC, cost):
        audit_reads._window(METRIC, since, until)  # refuse a bad window before waiting
        async with _one_at_a_time:
            return await _read_pieces(thread_id, user_id, since, until, cost)


async def _read_pieces(thread_id: str, user_id: str | None, since: str | None, until: str | None,
                       cost: dict[str, int]) -> dict:
    report = RestartHolds()

    def piece(deadline: Deadline) -> dict:
        started = time.monotonic()
        try:
            return audit_reads._read_audit_metric(
                thread_id, user_id, METRIC, since=since, until=until,
                readers={METRIC: report.advance}, deadline=deadline)
        finally:
            took = round((time.monotonic() - started) * 1000)
            cost["pieces"] += 1
            cost["read_ms"] += took
            cost["longest_piece_ms"] = max(cost["longest_piece_ms"], took)

    stalled = False
    while True:
        before = report.progress
        try:
            async with interrupt_at(audit_reads.TIMEOUT_SECONDS) as deadline:
                result = await run_bulk(piece, deadline)
            if report.done:
                return result
        except AuditReadError as exc:
            if exc.category != "timeout":
                raise
        # A piece cut by the deadline has kept its place. One that read nothing at all gets one
        # more try: a single stalled disk read should not lose the report, and an end is needed.
        if report.progress > before:
            stalled = False
        elif stalled:
            raise AuditReadError(
                "timeout", "The machine is too busy to read this report now, whatever the window. "
                "Call again in a few minutes.")
        else:
            stalled = True
        if await run_read(is_draining):
            raise AuditReadError(
                "restarting", "CORSIA is restarting, so this report stopped. Nothing was saved; "
                "call again after the restart.")
