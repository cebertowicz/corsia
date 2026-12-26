"""The calling-thread lookup behind plan and delegation tools stays off the event loop."""

from __future__ import annotations

import asyncio
import threading

import pytest

import tools.delegation as delegation
import tools.plans as plans
import tools.workflow_task_fields as workflow_task_fields

_PLAN_UPDATE = (
    plans.PlanUpdateTool,
    {"plan_id": "plan-1", "mutation_id": "m-1", "operation": "start", "params": {}},
)
_DELEGATE_STATUS = (delegation.DelegateStatusTool, {"thread_id": "no-such-target"})
_TOOLS = pytest.mark.parametrize(
    "tool_class,arguments", [_PLAN_UPDATE, _DELEGATE_STATUS], ids=["plan_update", "delegate_status"],
)


def _seed_caller() -> str:
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
            "VALUES ('caller','steve','native/test','t0','t0')"
        )
        db.commit()
    finally:
        db.close()
    return "caller"


@_TOOLS
@pytest.mark.asyncio
async def test_the_caller_is_looked_up_off_the_loop(isolated_db, monkeypatch, tool_class, arguments):
    caller = _seed_caller()
    loop_thread = threading.current_thread()
    lookup = delegation._current_thread_context
    threads: list[threading.Thread] = []

    def record(thread_id):
        threads.append(threading.current_thread())
        return lookup(thread_id)

    monkeypatch.setattr(delegation, "_current_thread_context", record)

    await tool_class().execute(_thread_id=caller, **arguments)

    assert len(threads) == 1
    assert threads[0] is not loop_thread


@_TOOLS
@pytest.mark.asyncio
async def test_the_lookup_refusals_keep_their_text(isolated_db, tool_class, arguments):
    assert await tool_class().execute(**arguments) == (
        "Error: delegation tools must be called from within a conversation."
    )
    assert await tool_class().execute(_thread_id="gone", **arguments) == (
        "Error: current conversation 'gone' was not found."
    )


@pytest.mark.parametrize(
    "tool,next_module,next_name",
    [
        (_PLAN_UPDATE, workflow_task_fields, "operation_workflows"),
        (_DELEGATE_STATUS, delegation, "read_delegate_status"),
    ],
    ids=["plan_update", "delegate_status"],
)
@pytest.mark.asyncio
async def test_a_cancel_during_the_lookup_runs_nothing_after_it(
    isolated_db, monkeypatch, tool, next_module, next_name,
):
    tool_class, arguments = tool
    caller = _seed_caller()
    lookup = delegation._current_thread_context
    entered, release = threading.Event(), threading.Event()
    finished: list[bool] = []
    after: list[bool] = []

    def held(thread_id):
        entered.set()
        # Bounded so a lookup that blocks the loop fails the test instead of hanging it.
        released = release.wait(5)
        row = lookup(thread_id)
        finished.append(released)
        return row

    monkeypatch.setattr(delegation, "_current_thread_context", held)
    monkeypatch.setattr(next_module, next_name, lambda *_args, **_kwargs: after.append(True))
    call = asyncio.create_task(tool_class().execute(_thread_id=caller, **arguments))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        call.cancel()
        await asyncio.sleep(0)
        assert not call.done()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await call
    assert finished == [True]
    assert after == []
