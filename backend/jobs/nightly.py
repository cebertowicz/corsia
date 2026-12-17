"""Nightly maintenance scheduler — runs the retention sweep, then the idle
worktree reaper, once per day.

Two triggers:
1. Nightly at 02:00 local time — primary trigger
2. Idle detection — if system idle 4+ hours and the sweep has not run today

The scheduler owns one terminal run record per UTC day. It still lives in the
``fact_extraction_runs`` table: the name is now wrong, but renaming it is a
schema change, and ``initialize_schema`` is create-fresh-or-refuse, so a rename
forces a SCHEMA_VERSION bump and an external converter run against every
existing database. Rename it to ``maintenance_runs`` at the next deliberate
schema version bump, not as a side effect of this removal.
That record is the ONLY throttle on the retention sweep, which is heavyweight
and destructive (shutil.rmtree over working/ dirs, per-session DB writes) and
has no internal rate limit of its own. Removing or bypassing the day gate turns
the sweep into an every-CHECK_INTERVAL recursive delete — see the once-per-day
tests in tests/test_nightly_terminal_state.py before changing this.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

from infra.constants import (
    NIGHTLY_HOUR,
    NIGHTLY_IDLE_THRESHOLD_HOURS as IDLE_THRESHOLD_HOURS,
    NIGHTLY_CHECK_INTERVAL as CHECK_INTERVAL,
    NIGHTLY_STARTUP_DELAY as STARTUP_DELAY,
)
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.time import utc_now_iso


def _has_run_today() -> bool:
    """Return whether today's recorded disposition blocks another attempt."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    db = get_db()
    try:
        row = db.execute(
            "SELECT status FROM fact_extraction_runs WHERE run_date = ?", (today,)
        ).fetchone()
    finally:
        db.close()
    return bool(row and row["status"] != "cancelled")


def _claim_today(run_date: str) -> bool:
    """Atomically claim today's maintenance slot. False if it is already taken.

    ``run_date`` is the table's PRIMARY KEY, so ``INSERT OR IGNORE`` is the claim:
    exactly one caller can insert it. This runs BEFORE the sweep, not after, for
    two reasons that both protect a destructive operation:

    * check-and-run is otherwise non-atomic — two schedulers could both observe
      no record and both run ``shutil.rmtree`` over the same directories.
    * if the claim cannot be written, this raises and the sweep does NOT run.
      Recording afterwards meant a failed write left no record, so the next
      interval swept again, and again, every CHECK_INTERVAL.

    A crash mid-sweep leaves the row as ``running``, which blocks further sweeps
    today. That is the safe direction for a recursive delete; tomorrow's date is
    a fresh key.
    """
    with write_transaction(None, scope="claim_nightly_maintenance") as db:
        cursor = db.execute(
            "INSERT OR IGNORE INTO fact_extraction_runs "
            "(run_date, status, result_json, ran_at) VALUES (?, ?, ?, ?)",
            (run_date, "running", "{}", utc_now_iso()),
        )
        return cursor.rowcount == 1


def _record_maintenance_terminal(
    run_date: str,
    status: str,
    *,
    error: str | None,
) -> None:
    """Persist one terminal disposition for today's maintenance attempt.

    This row is what stops the retention sweep running again today. It is
    written whatever the outcome, so a failing sweep does not retry in a loop.
    """
    result: dict[str, str] = {}
    if error is not None:
        result["error"] = error

    with write_transaction(None, scope="record_nightly_maintenance_terminal") as db:
        db.execute(
            "INSERT OR REPLACE INTO fact_extraction_runs "
            "(run_date, status, result_json, ran_at) VALUES (?, ?, ?, ?)",
            (run_date, status, json.dumps(result), utc_now_iso()),
        )


def _get_last_activity_time() -> datetime | None:
    """Return the timestamp of the most recent message in the DB."""
    db = get_db()
    # Skip between indexed thread IDs so orphan messages remain part of the maximum.
    row = db.execute(
        "WITH RECURSIVE ids(thread_id) AS (SELECT MIN(thread_id) FROM messages UNION ALL "
        "SELECT (SELECT MIN(thread_id) FROM messages WHERE thread_id > ids.thread_id) "
        "FROM ids WHERE ids.thread_id IS NOT NULL) SELECT MAX((SELECT MAX(created_at) "
        "FROM messages WHERE messages.thread_id = ids.thread_id)) AS last_at "
        "FROM ids WHERE ids.thread_id IS NOT NULL"
    ).fetchone()
    db.close()
    if not row or not row["last_at"]:
        return None
    try:
        ts = row["last_at"]
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        elif "+" not in ts and not ts.endswith("Z"):
            ts = ts + "+00:00"
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


def _is_system_idle(threshold_hours: int = IDLE_THRESHOLD_HOURS) -> bool:
    """Return True if no messages have been sent in the last N hours."""
    last_activity = _get_last_activity_time()
    if last_activity is None:
        return True
    idle_duration = datetime.now(timezone.utc) - last_activity
    return idle_duration >= timedelta(hours=threshold_hours)


def _should_run_nightly() -> bool:
    """Return True if it's the nightly window (02:00–03:00 local) and job hasn't run today."""
    if _has_run_today():
        return False
    return datetime.now().hour == NIGHTLY_HOUR


def _should_run_on_idle() -> bool:
    """Return True if system is idle and job hasn't run today."""
    if _has_run_today():
        return False
    return _is_system_idle(threshold_hours=IDLE_THRESHOLD_HOURS)


async def _run_job_safely() -> None:
    """Run once daily; record failures in ``finally`` to prevent repeated sweeps."""
    run_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # The worker may complete its claim while the caller is being cancelled.
    # Keep its result: run_in_db joins the worker before propagating cancellation.
    claimed = []

    def claim() -> bool:
        result = _claim_today(run_date)
        claimed.append(result)
        return result

    async def record_terminal(status: str, error: str | None) -> None:
        try:
            await run_in_db(_record_maintenance_terminal, run_date, status, error=error)
        except Exception as rec_err:
            logger.warning(
                "nightly_job: terminal record failed for status={}: {}",
                status,
                rec_err,
            )

    # Claim first: a failure here propagates and the sweep does not run.
    try:
        acquired = await run_in_db(claim)
    except asyncio.CancelledError as exc:
        if claimed and claimed[0]:
            await record_terminal("cancelled", str(exc) or "cancelled")
        raise
    if not acquired:
        logger.info("nightly_job: {} already claimed, skipping", run_date)
        return
    logger.info("nightly_job: starting maintenance for {}", run_date)

    status = "error"
    error: str | None = None
    try:
        # Thread lifecycle + retention sweep. Offloaded to a worker thread: the
        # sweep is synchronous and heavyweight (shutil.rmtree, working/ file
        # walks, per-session DB work) and must not block the event loop.
        from automation.managed_process_events import drain_retirements
        from core.thread_lifecycle import run_lifecycle_retention
        from infra.request_timing import prune_retention

        await asyncio.to_thread(run_lifecycle_retention)
        await asyncio.to_thread(prune_retention)
        await asyncio.to_thread(drain_retirements)
        status = "ok"
        logger.info("nightly_job: maintenance complete for {}", run_date)
    except asyncio.CancelledError as exc:
        status = "cancelled"
        error = str(exc) or "cancelled"
        raise
    except Exception as exc:
        status = "error"
        error = str(exc)
        logger.exception("nightly_job: lifecycle retention sweep failed")
    finally:
        await record_terminal(status, error)
    # Follow-up jobs run after the terminal record: their failures cannot change
    # the maintenance disposition already written. The model-free verdict batch shares
    # the same once-per-day claim.
    await _emit_learning_reports_safely()
    await _run_workflow_verdicts_safely()
    await _run_machinery_cost_safely()
    await _run_kpi_thresholds_safely(run_date)
    await _update_history_graph_safely()
    _start_worktree_reaper()


async def _run_scheduled_update_if_due(now: datetime | None = None) -> str | None:
    """Run the D7 scheduled-tick owner and log an unexpected lifecycle failure."""
    from automation.update_schedule import run_scheduled_tick

    try:
        return await run_scheduled_tick(now)
    except Exception:
        logger.exception("nightly_job: scheduled update tick failed")
        return None


async def _emit_learning_reports_safely() -> None:
    """Run the learning producer on the established once-daily job path."""
    from jobs.learning_report import emit_daily_reports

    try:
        await asyncio.to_thread(emit_daily_reports)
    except Exception:
        # This follow-up must not change the already-recorded maintenance disposition.
        logger.exception("nightly_job: learning report delivery failed")


async def _run_machinery_cost_safely() -> None:
    """Record missing machinery days without changing the maintenance result."""
    try:
        from jobs.machinery_cost import run_daily
        await asyncio.to_thread(run_daily)
    except Exception:
        logger.exception("nightly_job: machinery cost recording failed")


async def _run_workflow_verdicts_safely() -> None:
    """Run the bounded model-free daily verdict evaluation without breaking maintenance."""
    try:
        from jobs.workflow_verdicts import run_daily

        await asyncio.to_thread(run_daily)
    except Exception:
        logger.exception("nightly_job: workflow verdict evaluation failed")


def _kpi_window(run_date: str) -> tuple[datetime | None, datetime | None]:
    """The recorded times of the latest earlier run and of this one: the KPI step judges what settled between.

    Both ends are the same recorded ``ran_at`` values, so consecutive runs split time with no overlap and no gap.
    """
    db = get_db()
    try:
        rows = [db.execute(sql, (run_date,)).fetchone() for sql in (
            "SELECT MAX(ran_at) FROM fact_extraction_runs WHERE run_date < ?",
            "SELECT ran_at FROM fact_extraction_runs WHERE run_date = ?")]
    finally:
        db.close()
    since, until = (datetime.fromisoformat(row[0]).replace(tzinfo=timezone.utc) if row and row[0] else None
                    for row in rows)
    return since, until


async def _run_kpi_thresholds_safely(run_date: str) -> None:
    """Wake the owners of KPIs past their review line, without breaking maintenance."""
    try:
        from jobs.kpi_thresholds import run_daily

        since, until = _kpi_window(run_date)
        await asyncio.to_thread(run_daily, now=until, since=since)
    except Exception:
        logger.exception("nightly_job: kpi threshold wakes failed")


_REAPER_TASK: asyncio.Task | None = None


def _start_worktree_reaper() -> None:
    """Start one reaper pass beside the nightly loop, not inside it.

    A pass has no time limit, so awaiting it here would hold the next
    scheduled-update tick (a Tonight update can lapse its window) for as long
    as the pass runs. A pass still running when the next day's job comes round
    is left to finish; no second pass starts beside it.
    """
    global _REAPER_TASK
    if _REAPER_TASK is not None and not _REAPER_TASK.done():
        logger.info("nightly_job: worktree reaper pass still running; not starting another")
        return
    _REAPER_TASK = asyncio.create_task(_reap_worktrees_safely(), name="nightly-worktree-reaper")


async def _reap_worktrees_safely() -> None:
    """Run the idle worktree reaper once; log and swallow any failure."""
    try:
        from infra.worktree_reaper import reap_all_idle
        await asyncio.to_thread(reap_all_idle)
    except Exception:
        logger.exception("nightly_job: worktree reaper failed")


_HISTORY_GRAPH_TIMEOUT = 300
_HISTORY_GRAPH_FILTERS = 100_000


def _graph_filters_computed(stderr: bytes) -> int | None:
    """Read Git's trace counter; an absent counter is not proof of completion."""
    for line in stderr.splitlines():
        try:
            event = json.loads(line)
            if event.get("category") == "commit-graph" and event.get("key") == "filter-computed":
                return int(event["value"])
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    return None


def _update_history_graph() -> None:
    """Bound Git's work and report progress without blocking document saves."""
    from infra.backend_git import git_argv
    from infra.config import WORKSPACE
    from infra.guidance_git import workspace_repository
    from infra.guidance_states import history_is_off

    started = time.monotonic()
    count = "unknown"
    try:
        repo, reason = workspace_repository(Path(WORKSPACE))
        if repo is None:
            if history_is_off(reason):
                logger.info("nightly_job: history graph outcome=off commits={} elapsed_ms={:.0f}", count, (time.monotonic() - started) * 1000)
            else:
                logger.warning("nightly_job: history graph outcome=unavailable commits={} elapsed_ms={:.0f}: {}", count, (time.monotonic() - started) * 1000, reason)
            return
        remaining = _HISTORY_GRAPH_TIMEOUT - (time.monotonic() - started)
        if remaining <= 0:
            raise subprocess.TimeoutExpired("rev-list", _HISTORY_GRAPH_TIMEOUT)
        git = git_argv("-C", str(repo), "-c", "commit.gpgsign=false", "-c", "safe.bareRepository=explicit")
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        count = subprocess.run(
            [*git, "rev-list", "--count", "--all"],
            check=True, capture_output=True, timeout=remaining, env=env,
        ).stdout.decode().strip()
        remaining = _HISTORY_GRAPH_TIMEOUT - (time.monotonic() - started)
        if remaining <= 0:
            raise subprocess.TimeoutExpired("commit-graph", _HISTORY_GRAPH_TIMEOUT)
        args = [*git, "commit-graph", "write", "--reachable", "--changed-paths",
                "--split=replace", f"--max-new-filters={_HISTORY_GRAPH_FILTERS}"]
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={**env, "GIT_TRACE2_EVENT": "1"}) as process:
            try:
                _, stderr = process.communicate(timeout=remaining)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise RuntimeError("Git did not stop after SIGTERM; its graph lock may need attention")
                raise
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, args, stderr=stderr)
        computed = _graph_filters_computed(stderr)
        if computed is None:
            logger.warning("nightly_job: history graph outcome=unknown commits={} filters=unknown elapsed_ms={:.0f}", count, (time.monotonic() - started) * 1000)
            return
        outcome = "still filling" if computed >= _HISTORY_GRAPH_FILTERS else "complete"
        logger.info("nightly_job: history graph outcome={} commits={} filters={} elapsed_ms={:.0f}", outcome, count, computed, (time.monotonic() - started) * 1000)
    except subprocess.TimeoutExpired:
        logger.warning("nightly_job: history graph outcome=stopped at bound commits={} filters=unknown elapsed_ms={:.0f}", count, (time.monotonic() - started) * 1000)
    except Exception:
        logger.exception("nightly_job: history graph outcome=failed commits={} filters=unknown elapsed_ms={:.0f}", count, (time.monotonic() - started) * 1000)


async def _update_history_graph_safely() -> None:
    """Keep path-limited history reads fast without holding up saves."""
    try:
        await asyncio.to_thread(_update_history_graph)
    except Exception:
        logger.exception("nightly_job: history graph update failed")


async def nightly_job_loop() -> None:
    """Background loop for maintenance only; correction recording is arrival-driven."""
    await asyncio.sleep(STARTUP_DELAY)
    logger.info("nightly_job: loop started (checking every {}s)", CHECK_INTERVAL)
    while True:
        try:
            await _run_scheduled_update_if_due()
            if await run_in_db(_should_run_nightly):
                logger.info("nightly_job: nightly trigger fired (02:00 window)")
                await _run_job_safely()
            elif await run_in_db(_should_run_on_idle):
                logger.info("nightly_job: idle trigger fired ({}h+ idle)", IDLE_THRESHOLD_HOURS)
                await _run_job_safely()
        except Exception:
            logger.exception("nightly_job: loop error")
        await asyncio.sleep(CHECK_INTERVAL)
