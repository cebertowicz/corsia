"""A long worktree reaper pass never holds the nightly loop's later steps."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
async def test_daily_job_returns_while_the_reaper_pass_is_still_running(monkeypatch) -> None:
    from automation import managed_process_events
    from core import thread_lifecycle
    from infra import request_timing
    from jobs import nightly

    release = asyncio.Event()
    started = asyncio.Event()

    async def slow_pass() -> None:
        started.set()
        await release.wait()

    history_graph = AsyncMock()
    monkeypatch.setattr(nightly, "_claim_today", lambda _day: True)
    monkeypatch.setattr(nightly, "_record_maintenance_terminal", MagicMock())
    monkeypatch.setattr(thread_lifecycle, "run_lifecycle_retention", MagicMock())
    monkeypatch.setattr(request_timing, "prune_retention", MagicMock())
    monkeypatch.setattr(managed_process_events, "drain_retirements", MagicMock())
    monkeypatch.setattr(nightly, "_emit_learning_reports_safely", AsyncMock())
    monkeypatch.setattr(nightly, "_run_workflow_verdicts_safely", AsyncMock())
    monkeypatch.setattr(nightly, "_run_machinery_cost_safely", AsyncMock())
    monkeypatch.setattr(nightly, "_run_kpi_thresholds_safely", AsyncMock())
    monkeypatch.setattr(nightly, "update_history_graph", history_graph)
    monkeypatch.setattr(nightly, "_reap_worktrees_safely", slow_pass)
    monkeypatch.setattr(nightly, "_REAPER_TASK", None)

    await asyncio.wait_for(nightly._run_job_safely(), timeout=5)
    await asyncio.wait_for(started.wait(), timeout=5)

    history_graph.assert_awaited_once_with()
    assert not nightly._REAPER_TASK.done()
    release.set()
    await asyncio.wait_for(nightly._REAPER_TASK, timeout=5)


@pytest.mark.asyncio
async def test_reaper_pass_starts_before_a_slow_follow_up_job_finishes(monkeypatch) -> None:
    """A follow-up job that never returns must not keep the reaper pass from starting.

    On the old order the pass starts only after every follow-up job, so a
    follow-up that hangs (or a restart while the follow-ups run) leaves the
    pass unstarted for the night, because the day is already claimed.
    """
    from automation import managed_process_events
    from core import thread_lifecycle
    from infra import request_timing
    from jobs import nightly

    release = asyncio.Event()
    started = asyncio.Event()

    async def blocking_follow_up() -> None:
        await release.wait()

    async def quick_pass() -> None:
        started.set()

    monkeypatch.setattr(nightly, "_claim_today", lambda _day: True)
    monkeypatch.setattr(nightly, "_record_maintenance_terminal", MagicMock())
    monkeypatch.setattr(thread_lifecycle, "run_lifecycle_retention", MagicMock())
    monkeypatch.setattr(request_timing, "prune_retention", MagicMock())
    monkeypatch.setattr(managed_process_events, "drain_retirements", MagicMock())
    monkeypatch.setattr(nightly, "_emit_learning_reports_safely", blocking_follow_up)
    monkeypatch.setattr(nightly, "_run_workflow_verdicts_safely", AsyncMock())
    monkeypatch.setattr(nightly, "_run_machinery_cost_safely", AsyncMock())
    monkeypatch.setattr(nightly, "_run_kpi_thresholds_safely", AsyncMock())
    monkeypatch.setattr(nightly, "update_history_graph", AsyncMock())
    monkeypatch.setattr(nightly, "_reap_worktrees_safely", quick_pass)
    monkeypatch.setattr(nightly, "_REAPER_TASK", None)

    job = asyncio.create_task(nightly._run_job_safely())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
    finally:
        release.set()
        await asyncio.wait_for(job, timeout=5)


@pytest.mark.asyncio
async def test_no_second_reaper_pass_starts_beside_a_running_one(monkeypatch) -> None:
    from jobs import nightly

    release = asyncio.Event()
    calls = 0

    async def slow_pass() -> None:
        nonlocal calls
        calls += 1
        await release.wait()

    monkeypatch.setattr(nightly, "_reap_worktrees_safely", slow_pass)
    monkeypatch.setattr(nightly, "_REAPER_TASK", None)

    nightly._start_worktree_reaper()
    first = nightly._REAPER_TASK
    await asyncio.sleep(0)
    nightly._start_worktree_reaper()

    assert nightly._REAPER_TASK is first
    release.set()
    await asyncio.wait_for(first, timeout=5)
    assert calls == 1

    nightly._start_worktree_reaper()
    await asyncio.wait_for(nightly._REAPER_TASK, timeout=5)
    assert nightly._REAPER_TASK is not first
    assert calls == 2
