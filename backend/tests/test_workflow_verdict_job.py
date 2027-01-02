"""The bounded workflow verdict batch in the existing nightly scheduler."""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.workflow_verdict_rules import Snapshot, WorkflowHistory
from core.workflow_verdicts import Run
from tests.test_workflow_verdict_read import NOW, db, live_workflow_owners, node  # noqa: F401 - shared fixtures


def _snapshot() -> Snapshot:
    return Snapshot("2026-10-20T00:00:00+00:00", (), subjects=frozenset({"workflow:test@v1"}))


def test_run_counts_separate_all_runs_from_outcomes_by_run_and_version() -> None:
    from jobs.workflow_verdicts import run_counts

    def run(run_id: str, version: str, state: str, cost: float | None, ended: str | None = "2026-10-02") -> Run:
        return Run(run_id, version, ("", "", ""), "2026-10-01", ended, state, cost=cost)

    history = WorkflowHistory("demo", None, (
        run("a", "v1", "accepted", 1.0), run("b", "v1", "failed", None),
        run("c", "v2", "accepted", None), run("d", "v3", "accepted", 2.0),
        run("open", "v3", "active", None, None), run("e", "v4", "failed", None)))

    # v4 has no outcome, so it has nothing to price and is not counted as outcomes priced.
    assert run_counts(Snapshot("2026-10-20", (history,))) == {
        "settled": 5, "priced": 2, "outcomes": 3, "outcomes_priced": 2,
        "versions": 4, "versions_priced": 1, "versions_outcomes_priced": 2}


def test_daily_verdict_batch_records_and_wakes_in_one_transaction(monkeypatch) -> None:
    from jobs import workflow_verdicts

    db = MagicMock()
    evaluation = SimpleNamespace(verdict=SimpleNamespace(word="keep", reason="quality_better"))
    write = MagicMock(return_value=workflow_verdicts.evaluator.Written(1, 0))
    wake = MagicMock(return_value=1)

    @contextmanager
    def transaction(*_args, **_kwargs):
        yield db

    monkeypatch.setattr(workflow_verdicts, "get_db", lambda: db)
    monkeypatch.setattr(workflow_verdicts, "read_open_snapshot", lambda *_args, **_kwargs: _snapshot())
    monkeypatch.setattr(workflow_verdicts, "price_snapshot", lambda _db, snapshot, **_kwargs: snapshot)
    monkeypatch.setattr(workflow_verdicts, "compute", lambda _snapshot: [evaluation])
    monkeypatch.setattr(workflow_verdicts, "evaluate_trials", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(workflow_verdicts, "write_transaction", transaction)
    monkeypatch.setattr(workflow_verdicts.evaluator, "write_verdicts", write)
    monkeypatch.setattr(workflow_verdicts.evaluator, "wake_owners", wake)

    report = workflow_verdicts.run_daily()

    assert report.recorded == report.woken == 1
    write.assert_called_once_with(db, [evaluation])
    wake.assert_called_once_with(db)


def test_an_idle_owner_is_started_once_after_the_commit_and_a_refused_one_is_not(db, monkeypatch) -> None:
    from core.workflow_verdict_rules import Evaluation, decide
    from events import delivery
    from infra import app_loop, thread_execution
    from infra.send_types import SendRejected
    from jobs import workflow_verdicts
    from tests.test_workflow_verdicts import history, plan_for, runs

    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('capped','steve','capped','t','t')")
    db.commit()
    evaluations = []
    for owner, version in (("root", "v2"), ("capped", "v3"), ("root", "v4")):
        source = history(runs("v1", 1, started=40, ended=30), runs(version, 2))
        plan = plan_for(source, version)
        evaluations.append(Evaluation(plan.subject, owner, plan, decide(source, plan, NOW), True))
    enqueue, started = delivery.enqueue_event_wake, []
    path = db.execute("PRAGMA database_list").fetchone()["file"]

    def accept(thread_id, *args, **kwargs):
        if thread_id == "capped":
            raise SendRejected(409, "model's cap can't fit a checkpoint")
        return enqueue(thread_id, *args, **kwargs)

    async def drive(thread_id) -> None:
        """Record who is started and how many verdict messages are committed: ``get_db`` would be the job's own."""
        with closing(sqlite3.connect(path)) as reader:
            (queued,) = reader.execute("SELECT COUNT(*) FROM messages WHERE thread_id=? AND id LIKE 'verdict:wake:%'",
                                       (thread_id,)).fetchone()
        started.append((thread_id, queued))

    monkeypatch.setattr(delivery, "enqueue_event_wake", accept)
    monkeypatch.setattr(thread_execution, "drive_idle_thread", drive)
    monkeypatch.setattr(app_loop, "submit", lambda coroutine: asyncio.run(coroutine))
    monkeypatch.setattr(workflow_verdicts, "read_open_snapshot", lambda *_args, **_kwargs: _snapshot())
    monkeypatch.setattr(workflow_verdicts, "price_snapshot", lambda _db, snapshot, **_kwargs: snapshot)
    monkeypatch.setattr(workflow_verdicts, "compute", lambda _snapshot: evaluations)
    monkeypatch.setattr(workflow_verdicts, "evaluate_trials", lambda *_args, **_kwargs: [])

    assert workflow_verdicts.run_daily().woken == 2
    assert started == [("root", 2)]
    assert workflow_verdicts.run_daily().woken == 0
    assert started == [("root", 2)]


def test_a_workflow_version_with_runs_and_no_events_is_planned_once_and_a_reached_one_drops_out(db, monkeypatch) -> None:
    from core import workflow_verdict_evaluator as evaluator
    from jobs import workflow_verdicts

    node(db, "run")
    node(db, "old", version="v0", created="2026-09-01T00:00:00Z", ended="2026-09-02T00:00:00Z")
    db.execute("INSERT INTO outcome_events (id,dedupe_key,event_name,source,provenance,ts,observed_ts,subject_key,"
               "attributes) VALUES ('r','r','measurement.verdict.reached','corsia','instrumented','2026-10-01',"
               "'2026-10-01','workflow:sdlc-process@v0','{}')")
    db.commit()
    assert db.execute("SELECT COUNT(*) FROM outcome_events WHERE event_name='measurement.verdict.planned'").fetchone()[0] == 0

    for _ in range(2):
        report = workflow_verdicts.run_daily(now=NOW)
        assert report.open_subjects == report.evaluated == 1
    rows = db.execute("SELECT subject_key FROM outcome_events WHERE event_name='measurement.verdict.planned'").fetchall()
    assert [row["subject_key"] for row in rows] == ["workflow:sdlc-process@v1"]


@pytest.mark.asyncio
async def test_nightly_runs_verdict_batch_after_successful_maintenance(monkeypatch) -> None:
    from automation import managed_process_events
    from core import thread_lifecycle
    from infra import request_timing
    from jobs import nightly

    record = MagicMock()
    verdicts = AsyncMock()
    reaper = AsyncMock()
    monkeypatch.setattr(nightly, "_claim_today", lambda _day: True)
    monkeypatch.setattr(nightly, "_record_maintenance_terminal", record)
    monkeypatch.setattr(thread_lifecycle, "run_lifecycle_retention", MagicMock())
    monkeypatch.setattr(request_timing, "prune_retention", MagicMock())
    monkeypatch.setattr(managed_process_events, "drain_retirements", MagicMock())
    monkeypatch.setattr(nightly, "_run_workflow_verdicts_safely", verdicts)
    monkeypatch.setattr(nightly, "_reap_worktrees_safely", reaper)
    monkeypatch.setattr(nightly, "_REAPER_TASK", None)

    await nightly._run_job_safely()
    await nightly._REAPER_TASK

    assert record.call_args.args[1] == "ok"
    verdicts.assert_awaited_once_with()
    reaper.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_nightly_keeps_the_error_disposition_when_maintenance_fails(monkeypatch) -> None:
    from automation import managed_process_events
    from core import thread_lifecycle
    from infra import request_timing
    from jobs import nightly

    record = MagicMock()
    verdicts = AsyncMock()
    monkeypatch.setattr(nightly, "_claim_today", lambda _day: True)
    monkeypatch.setattr(nightly, "_record_maintenance_terminal", record)
    monkeypatch.setattr(thread_lifecycle, "run_lifecycle_retention", MagicMock(side_effect=RuntimeError("retention failed")))
    monkeypatch.setattr(request_timing, "prune_retention", MagicMock())
    monkeypatch.setattr(managed_process_events, "drain_retirements", MagicMock())
    monkeypatch.setattr(nightly, "_run_workflow_verdicts_safely", verdicts)
    monkeypatch.setattr(nightly, "_reap_worktrees_safely", AsyncMock())

    await nightly._run_job_safely()

    assert record.call_args.args[1] == "error"
    verdicts.assert_awaited_once_with()
