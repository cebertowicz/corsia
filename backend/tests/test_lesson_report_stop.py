"""A native turn's Stop ends the lesson report that turn is waiting for."""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from tests.test_lesson_report_adapters import report_target as report_target


def _running_turn(monkeypatch, turn_id):
    """Register one live native turn on the report's caller; return its stop event and identity."""
    from core.native_turn_control import TurnCancelEvent
    from infra import state
    from infra.thread_input_types import TurnIdentity

    identity = TurnIdentity(turn_id, 1)
    event = TurnCancelEvent()
    event.bind_turn_identity(identity)
    monkeypatch.setitem(state._active_turns, "owner", event)
    return event, identity


@pytest.mark.asyncio
async def test_native_stop_interrupts_the_running_report(report_target, monkeypatch):  # noqa: F811
    """The native loop lets a running tool finish, so the report has to notice the Stop itself."""
    from loguru import logger

    from core import lesson_report_access
    from core.lesson_report_db import report_snapshot
    from core.turns_steps import USER_INTERRUPTION_TOOL_RESULT
    from infra import agent_pool_route

    _db, _app, tool = report_target
    event, identity = _running_turn(monkeypatch, "turn")
    started, query_done = threading.Event(), threading.Event()
    slow = ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 60000000) "
            "SELECT count(*) FROM n")

    def slow_collect(*, cancellation_event=None, **_kwargs):
        started.set()
        with report_snapshot(cancellation_event=cancellation_event) as db:
            db.execute(slow).fetchone()
            query_done.set()
        raise ValueError("query finished")  # Reaching here means the query was not interrupted.

    monkeypatch.setattr(lesson_report_access, "collect_for_identity", slow_collect)
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    lines = []
    sink = logger.add(lines.append, format="{message}")
    call = asyncio.create_task(tool.execute(
        _thread_id="owner", _host_access_turn_identity=identity, scope="all", range="all"))
    try:
        assert await asyncio.to_thread(started.wait, 10), "the stand-in query never started"
        event.set()
        # A generous safety stop only: the interruption must end the call well before this.
        result = await asyncio.wait_for(call, 30)
        assert not query_done.is_set(), "the query ran to the end instead of being interrupted"
        assert result == USER_INTERRUPTION_TOOL_RESULT
        logged = [line for line in lines if line.startswith("lesson_report_call ")]
        assert len(logged) == 1
        assert json.loads(logged[0][len("lesson_report_call "):])["outcome"] == "cancelled"
    finally:
        logger.remove(sink)
        if not call.done():
            call.cancel()


@pytest.mark.asyncio
async def test_a_stopped_report_is_recorded_as_failed(report_target, monkeypatch):  # noqa: F811
    """The dispatch, the stored row and the chat row all say the report did not succeed."""
    from core import lesson_report_access, step_handler
    from infra import agent_pool_route
    from tools import dispatch_ownership

    db, _app, tool = report_target
    event, identity = _running_turn(monkeypatch, "turn")
    started = threading.Event()

    def until_cancelled(*, cancellation_event=None, **_kwargs):
        started.set()
        assert cancellation_event.wait(timeout=30)
        raise lesson_report_access.LessonReportCollectionCancelled("stopped")

    monkeypatch.setattr(lesson_report_access, "collect_for_identity", until_cancelled)
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    call = asyncio.create_task(tool.execute(
        _thread_id="owner", _host_access_turn_identity=identity, scope="all", range="all"))
    assert await asyncio.to_thread(started.wait, 10), "the stand-in report never started"
    event.set()
    result = await asyncio.wait_for(call, 30)

    dispatched = []

    def settle(_dispatch_id, outcome):
        dispatched.append(outcome)
        return True

    monkeypatch.setattr("plans.public.settle_tool_dispatch", settle)
    monkeypatch.setattr("infra.product_events.emit_product_event", lambda *_args, **_kwargs: None)
    await dispatch_ownership.settle_completed_call("lesson_report", "owner", "dispatch", result, "turn")
    assert dispatched == ["refused"]

    async def broadcast(_frame):
        return None

    async def run_job(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(step_handler, "run_in_db", run_job)
    handler = step_handler.StepHandler("owner", {"model": "test/model"}, broadcast, "turn")
    handler.bind_turn_identity(identity)
    await handler.handle("tool_calls_start", {
        "tools": [{"id": "call", "name": "lesson_report", "hint": "", "args": "{}"}],
        "tool_call_dicts": [{"id": "call", "type": "function",
                             "function": {"name": "lesson_report", "arguments": "{}"}}],
    })
    portable = await handler.handle("tool_complete", {"id": "call", "name": "lesson_report", "result": result})
    [row] = db.execute("SELECT content, metadata FROM messages WHERE thread_id='owner' AND role='tool'").fetchall()
    assert row["content"] == result
    assert json.loads(row["metadata"])["is_error"] is True
    assert portable.is_error is True
    assert handler.tool_calls[0]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_another_turns_stop_leaves_the_report_alone(report_target, monkeypatch):  # noqa: F811
    from infra.thread_input_types import TurnIdentity

    _db, _app, tool = report_target
    event, _identity = _running_turn(monkeypatch, "newer-turn")
    event.set()
    result = json.loads(await tool.execute(
        _thread_id="owner", _host_access_turn_identity=TurnIdentity("turn", 1), scope="project", project="project"))
    assert len(result["rows"]) == 20


@pytest.mark.asyncio
async def test_cancelling_the_call_still_cancels_it(report_target, monkeypatch):  # noqa: F811
    """A cancelled task must end as cancelled, never as an ordinary tool result."""
    from core import lesson_report_access
    from infra import agent_pool_route

    _db, _app, tool = report_target
    event, identity = _running_turn(monkeypatch, "turn")
    started = threading.Event()

    def until_cancelled(*, cancellation_event=None, **_kwargs):
        started.set()
        assert cancellation_event.wait(timeout=30)
        raise lesson_report_access.LessonReportCollectionCancelled("stopped")

    monkeypatch.setattr(lesson_report_access, "collect_for_identity", until_cancelled)
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    call = asyncio.create_task(tool.execute(
        _thread_id="owner", _host_access_turn_identity=identity, scope="all", range="all"))
    assert await asyncio.to_thread(started.wait, 10), "the stand-in report never started"
    call.cancel()
    event.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, 30)
