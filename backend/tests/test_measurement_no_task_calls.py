"""Calls with no plan task, beside calls with one, read for an agent from the two tables Plans writes.

* Per top-level agent (a worker's calls count under its parent), per local day, and for the scope.
* Calls with a task are counted only from the instant counting no-task calls started, and no earlier day is
  listed. The response says the two counts are dated by different events.
* Days are the viewer's zone's; pages carry the scope's total every time; another project never appears.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.plan_execution_helpers import add_task

UTC = ZoneInfo("UTC")
NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)


def _thread(db, thread_id: str, project: str | None, *, parent: str | None = None) -> None:
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,'t','t') ON CONFLICT(id) DO NOTHING",
               (project or "p-a", project or "p-a"))
    db.execute(
        "INSERT INTO threads (id,user_id,title,project_id,parent_thread_id,agent_enabled,agent_status,created_at,"
        "updated_at) VALUES (?,'steve',?,?,?,?,'active','t','t')",
        (thread_id, f"Title {thread_id}", project, parent, int(parent is None)),
    )


def _attempt(db, thread_id: str) -> str:
    """A real selected attempt for this thread, the row a recorded call points at."""
    from plans import admission, service

    plan = service.ensure_plan("thread", thread_id, db=db)
    task = add_task(db, plan.id, f"Task of {thread_id}")
    admission.activate(task.id, expected_revision=task.revision, actor_id=thread_id, provenance="test.no_task", db=db)
    return db.execute("SELECT id FROM plan_node_attempts WHERE executor_thread_id=?", (thread_id,)).fetchone()["id"]


def _no_task(db, turn: str, thread_id: str, calls: int, at: str) -> None:
    db.execute("INSERT INTO plan_unattributed_dispatches (turn_id,thread_id,call_count,plan_state,created_at) "
               "VALUES (?,?,?,'none',?)", (turn, thread_id, calls, at))


def _with_task(db, attempt: str, count: int, at: str, tag: str) -> None:
    for index in range(count):
        db.execute("INSERT INTO plan_tool_dispatches (id,attempt_id,turn_id,tool_name,started_at) "
                   "VALUES (?,?,'turn','bash',?)", (f"{tag}-{index}", attempt, at))


@pytest.fixture
def seeded(isolated_db):
    from infra.database import get_db

    db = get_db()
    try:
        _thread(db, "agent-a", "p-a")
        _thread(db, "worker-a", None, parent="agent-a")
        _thread(db, "agent-b", "p-a")
        _thread(db, "agent-other", "p-b")
        attempts = {name: _attempt(db, name) for name in ("agent-a", "worker-a", "agent-b", "agent-other")}
        # Counting starts at 10:00 on Nov 2: the with-task calls before it, and Nov 1, are never counted.
        _with_task(db, attempts["agent-a"], 5, "2026-11-01T09:00:00+00:00", "before-day")
        _with_task(db, attempts["agent-a"], 4, "2026-11-02T09:00:00.000001+00:00", "before-instant")
        _no_task(db, "t1", "agent-a", 3, "2026-11-02T10:00:00.250000+00:00")
        _with_task(db, attempts["agent-a"], 2, "2026-11-02T11:00:00+00:00", "a-2")
        _no_task(db, "t2", "worker-a", 4, "2026-11-03T08:00:00+00:00")
        _with_task(db, attempts["worker-a"], 6, "2026-11-03T09:00:00+00:00", "w-3")
        _no_task(db, "t3", "agent-b", 1, "2026-11-04T03:00:00+00:00")
        _no_task(db, "t4", "agent-other", 50, "2026-11-03T08:00:00+00:00")
        _with_task(db, attempts["agent-other"], 50, "2026-11-03T08:00:00+00:00", "o-3")
        db.commit()
        yield db
    finally:
        db.close()


def _read(db, project="p-a", agent=None, zone=UTC, first=None, last=None, **page):
    from api.measurement_no_task_calls import no_task_calls

    params = {"user_id": "steve", "scope_project": project, "scope_agent": agent}
    return no_task_calls(db, params, zone, first, last, now=NOW, **page)


def test_counts_per_agent_per_day_and_for_the_project_from_when_counting_started(seeded):
    body = _read(seeded)

    assert body["counting_started"] == "2026-11-02T10:00:00.250000+00:00"
    assert body["window"] == {"from": "2026-11-02", "to": "2026-11-05"}
    assert body["total"] == {"calls_without_task": 8, "calls_with_task": 8, "share_without_task": 0.5}
    assert [(row["id"], row["label"], row["calls_without_task"], row["calls_with_task"]) for row in body["agents"]] == [
        ("agent-a", "Title agent-a", 7, 8), ("agent-b", "Title agent-b", 1, 0)]
    assert body["agents"][1]["share_without_task"] == 1.0
    assert [(row["day"], row["calls_without_task"], row["calls_with_task"], row["share_without_task"])
            for row in body["days"]] == [("2026-11-02", 3, 2, 0.6), ("2026-11-03", 4, 6, 0.4),
                                         ("2026-11-04", 1, 0, 1.0), ("2026-11-05", 0, 0, None)]
    assert body["next_offset"] is None
    assert len(body["limits"]) == 4 and "lower bound" in body["limits"][0]
    assert "when their Turn ended" in body["limits"][2]


def test_one_agent_reads_its_own_days_with_its_workers(seeded):
    body = _read(seeded, project="p-a", agent="agent-a")

    assert [row["id"] for row in body["agents"]] == ["agent-a"]
    assert body["total"] == {"calls_without_task": 7, "calls_with_task": 8, "share_without_task": 0.4667}


def test_days_are_the_viewers_and_a_window_narrows_them(seeded):
    body = _read(seeded, zone=ZoneInfo("America/Los_Angeles"))
    # 03:00 UTC on Nov 4 is the evening of Nov 3 in Los Angeles.
    assert [(row["day"], row["calls_without_task"]) for row in body["days"]][:3] == [
        ("2026-11-02", 3), ("2026-11-03", 5), ("2026-11-04", 0)]

    narrowed = _read(seeded, first=date(2026, 10, 1), last=date(2026, 11, 3))
    assert narrowed["window"] == {"from": "2026-11-02", "to": "2026-11-03"}
    assert narrowed["total"]["calls_without_task"] == 7

    assert _read(seeded, last=date(2026, 11, 1))["window"] is None


def test_a_zone_whose_midnight_is_off_the_hour_splits_the_hour_at_it(seeded):
    from core.measurement_scope import ScopeError

    # Kolkata's midnight is 18:30 UTC: 18:29 is still Nov 3 there, 18:30 is Nov 4.
    _no_task(seeded, "k1", "agent-b", 2, "2026-11-03T18:29:59+00:00")
    _no_task(seeded, "k2", "agent-b", 5, "2026-11-03T18:30:00+00:00")
    seeded.commit()
    body = _read(seeded, zone=ZoneInfo("Asia/Kolkata"))
    by_day = {row["day"]: row["calls_without_task"] for row in body["days"]}
    # Nov 3 Kolkata: t2 (08:00Z) and k1; Nov 4: k2 and t3 (03:00Z Nov 4 is 08:30 local).
    assert (by_day["2026-11-03"], by_day["2026-11-04"]) == (4 + 2, 5 + 1)

    with pytest.raises(ScopeError):
        _read(seeded, last=date(2026, 11, 6))
    with pytest.raises(ScopeError):
        _read(seeded, last=date(9999, 12, 31))


def test_pages_carry_the_total_and_point_at_the_next(seeded):
    first = _read(seeded, limit=1)
    second = _read(seeded, offset=1, limit=1)
    last = _read(seeded, offset=3, limit=1)

    assert first["total"] == second["total"] == last["total"]
    assert (first["next_offset"], second["next_offset"], last["next_offset"]) == (1, 2, None)
    assert [row["day"] for row in (first["days"] + second["days"])] == ["2026-11-02", "2026-11-03"]
    assert [row["id"] for row in (first["agents"] + second["agents"])] == ["agent-a", "agent-b"]
    assert last["agents"] == []


def test_nothing_counted_yet_says_so(isolated_db):
    from infra.database import get_db

    db = get_db()
    try:
        body = _read(db)
    finally:
        db.close()
    assert body["counting_started"] is None and body["window"] is None
    assert body["total"] == {"calls_without_task": 0, "calls_with_task": 0, "share_without_task": None}


def test_route_answers_for_an_agent_tool(seeded, monkeypatch):
    from api import measurement

    monkeypatch.setattr("api.measurement_no_task_calls.datetime", _Clock)
    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: {"id": "steve"}
    client = TestClient(app)

    response = client.get("/api/measurement/no-task-calls?project=p-a&agent=none&timezone=UTC")
    assert response.status_code == 200
    assert len(response.content) < 32_768
    body = response.json()
    assert body["scope"] == {"project": "p-a", "agent": None} and body["total"]["calls_without_task"] == 8
    assert "agent-other" not in response.text
    assert client.get("/api/measurement/no-task-calls?project=p-a&agent=none&timezone=UTC"
                      "&from=2026-11-04&to=2026-11-03").status_code == 400
    assert client.get("/api/measurement/no-task-calls?project=p-a&agent=none&timezone=Nowhere").status_code == 422
    assert client.get("/api/measurement/no-task-calls?project=p-a&agent=none&timezone=UTC"
                      "&to=9999-12-31").status_code == 400


class _Clock(datetime):
    """The module's clock pinned to ``NOW``; parsing and arithmetic stay datetime's own."""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)
