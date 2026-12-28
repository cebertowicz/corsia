"""A user's Stop holds against both plan reminders, whichever side commits the cancel (#5392).

Each runtime is stopped through ``ws._do_stop`` with its own Stop code running;
only the vendor process and the provider call are stand-ins. The reminders are
the real sources, driven by the real sweep.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core import stop_causes
from tests.test_cc_tool_result_echo_binding import _seed_thread
from tests.test_stop_receipts import _clear_live_turn_state as _clear_live_turn_state
from tests.test_stop_receipts import _settle_stop_work

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

SID = "thread-1"
USER = {"id": "user-1"}
REMINDER, WATCHDOG = "plan.liveness_wake", "plan.watchdog_wake"


@pytest.fixture
def working(isolated_db, monkeypatch):
    """An agent mid-Turn on its own active task, with its reminder armed."""
    from automation import plan_liveness
    from infra.database import get_db
    from plans import admission, service

    # Another file's Stop can end with its test's loop and leave its mark in this process.
    monkeypatch.setattr(stop_causes, "_USER_STOPS", set())
    db = get_db()
    identity = _seed_thread(db)
    plan = service.ensure_plan("thread", SID, db=db)
    node = service.add_node(
        plan.id, kind="task", title="Work", acceptance_criteria="Done", db=db,
    )
    service.transition_node(node.id, "active", db=db)
    admission.select(node.id, actor_id=SID, provenance="test", db=db, touch=False)
    plan_liveness.on_turn_complete(SID, db=db)
    db.commit()
    yield SimpleNamespace(db=db, identity=identity, node=node.id)
    db.close()


def _turn(db) -> tuple:
    return tuple(db.execute("SELECT status,error FROM active_turns WHERE id='turn-1'").fetchone())


async def _wakes(db, *, start: datetime | None = None, minutes=(61, 121, 241)) -> list[list[str]]:
    """The wakes each sweep sends, at these minutes after ``start``."""
    from automation.continuation import runner

    start = start or datetime.now(timezone.utc)
    sweeps: list[list[str]] = []
    for minute in minutes:
        sent: list[str] = []

        async def deliver(_thread_id, event, _summary, _details, sent=sent):
            sent.append(event)
            return True

        await runner.sweep((start + timedelta(minutes=minute)).isoformat(), db=db, deliver=deliver)
        sweeps.append(sorted(sent))
    return sweeps


def _written_to_again(db, at: datetime) -> None:
    from automation import plan_liveness

    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch) "
        "SELECT 'again',thread_id,execution_epoch,model,'completed',?,?,boot_epoch "
        "FROM active_turns WHERE id='turn-1'", (at.replace(tzinfo=None).isoformat(),) * 2,
    )
    plan_liveness.on_turn_complete(SID, db=db)
    db.commit()


async def _stop_harness(harness, working, monkeypatch):
    """Stop a live Claude Code or Codex Turn that is inside a tool call."""
    import ws
    from infra import state
    from subagents.child_thread import persist_assistant_step
    from tests.test_document_live_requester_stop import harness_owner

    step = persist_assistant_step(
        SID, content="", turn_id=working.identity.turn_id, db=working.db,
        tool_uses=[{"id": "call", "name": "write_file", "arguments": {}}],
    )
    working.db.commit()
    call = asyncio.create_task(asyncio.sleep(3600))
    monkeypatch.setitem(state._active_turns, SID, asyncio.Event())
    await harness_owner(
        harness, working.identity, call, {"owner": SID, "db": working.db}, monkeypatch, asyncio.Event(), step,
    )
    receipt = await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    await asyncio.gather(call, return_exceptions=True)
    return receipt


async def _stop_native(working, monkeypatch):
    """Stop a native Turn that is waiting on its provider."""
    import ws
    from core import native_turn_runtime
    from core.native_turn_control import TurnCancelEvent
    from infra import state

    waiting = asyncio.Event()

    async def provider(*, on_step, cancel_event, **_kwargs):
        waiting.set()
        await cancel_event.wait()
        await on_step("turn_cancelled", {})

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", provider)
    event = TurnCancelEvent()
    event.bind_turn_identity(working.identity)
    monkeypatch.setitem(state._active_turns, SID, event)
    turn = asyncio.create_task(native_turn_runtime.run_tracked_turn(native_turn_runtime.NativeTurn(
        agent=SimpleNamespace(), thread_id=SID, content="", model="test/model", turn_provider={},
        handler=SimpleNamespace(handle=AsyncMock(), step_ids=[]), cancel_event=event, identity=working.identity,
    )))
    monkeypatch.setitem(state._active_turn_tasks, SID, turn)
    await waiting.wait()
    receipt = await ws._do_stop(USER, SID, event, None, working.identity.turn_id)
    await asyncio.gather(turn, return_exceptions=True)
    return receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", ["claude-code", "codex", "native", "none"])
async def test_a_stopped_agent_is_not_restarted_by_its_plan(working, monkeypatch, runtime):
    """``none``: the runtime is gone, so Stop commits the cancel itself."""
    import ws
    from host_access.processes import PROCESS_OWNER
    from ws import stop_control

    monkeypatch.setattr(PROCESS_OWNER, "terminate_turn", AsyncMock())
    commit, committed_by_stop = stop_control._commit_stop_terminal, []

    def spy(*args, **kwargs):
        result = commit(*args, **kwargs)
        committed_by_stop.append(result[1] is not None)
        return result

    monkeypatch.setattr(stop_control, "_commit_stop_terminal", spy)
    if runtime == "native":
        receipt = await _stop_native(working, monkeypatch)
    elif runtime == "none":
        receipt = await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    else:
        receipt = await _stop_harness(runtime, working, monkeypatch)
    await _settle_stop_work()

    assert receipt.outcome == "stopped"
    assert committed_by_stop == [runtime == "none"], "the case must cover the side it names"
    assert await _wakes(working.db) == [[], [], []]
    assert _turn(working.db) == ("cancelled", "stopped")


@pytest.mark.asyncio
async def test_a_stopped_agent_written_to_again_is_watched_from_that_turn(working):
    """Hours of silence after a Stop come due as nothing, not as a run of wakes."""
    import ws

    await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    await _settle_stop_work()
    again = datetime.now(timezone.utc) + timedelta(hours=5)
    _written_to_again(working.db, again)

    from automation.continuation.sources.watchdog import WatchdogSource

    due = WatchdogSource().due
    assert due((again + timedelta(minutes=59)).isoformat(), db=working.db) == []
    [request] = due((again + timedelta(minutes=61)).isoformat(), db=working.db)
    assert request.details["cycle"] == 0
    assert REMINDER in (await _wakes(working.db, start=again, minutes=(59,)))[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [
    ("error", "boom"),       # a crash
    ("cancelled", None),     # a retired runtime, a preempted or a never-started Turn
])
async def test_an_ending_nobody_asked_for_keeps_both_reminders(working, ending):
    from core.turn_core import persist_turn_terminal

    persist_turn_terminal(working.identity.turn_id, *ending, db=working.db)
    working.db.commit()

    assert _turn(working.db) == ending
    assert (await _wakes(working.db, minutes=(61,)))[0] == [REMINDER, WATCHDOG]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [("completed", None), ("error", "boom")])
async def test_a_stop_of_a_turn_that_finishes_first_changes_nothing(working, monkeypatch, ending):
    """The agent's own ending wins the race, so its plan still brings it back."""
    import ws
    from core.turn_core import persist_turn_terminal
    from subagents import codex_runtime

    async def finishes_first(*_args, **_kwargs):
        persist_turn_terminal(working.identity.turn_id, *ending, db=working.db)
        working.db.commit()
        return False

    monkeypatch.setattr(codex_runtime, "has_pending_or_live", lambda _sid: True)
    monkeypatch.setattr(codex_runtime, "stop", finishes_first)
    receipt = await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    await _settle_stop_work()

    assert receipt.outcome == "already_terminal"
    assert _turn(working.db) == ending
    assert working.identity.turn_id not in stop_causes._USER_STOPS
    assert (await _wakes(working.db, minutes=(61,)))[0] == [REMINDER, WATCHDOG]


@pytest.mark.asyncio
async def test_a_stop_of_a_turn_that_has_already_ended_leaves_no_mark(working):
    import ws
    from core.turn_core import persist_turn_terminal

    persist_turn_terminal(working.identity.turn_id, "completed", db=working.db)
    working.db.commit()
    receipt = await ws._do_stop(USER, SID, None, None, working.identity.turn_id)

    assert receipt.outcome == "already_terminal"
    assert working.identity.turn_id not in stop_causes._USER_STOPS
    assert (await _wakes(working.db, minutes=(61,)))[0] == [REMINDER, WATCHDOG]


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_commits_first", [True, False])
async def test_a_plan_limit_stop_keeps_its_own_reason_and_its_continue_input(
    working, monkeypatch, runtime_commits_first,
):
    from core.stop_causes import PLAN_LIMIT_REASON, PlanLimitStop
    from core.turn_core import persist_turn_terminal
    from infra.plan_limit_continue import continue_message_id
    from subagents import codex_runtime
    from ws.stop_control import stop_turn_for_cause

    async def stop(*_args, **_kwargs):
        if runtime_commits_first:
            persist_turn_terminal(working.identity.turn_id, "cancelled", PlanLimitStop(), db=working.db)
            working.db.commit()
        return runtime_commits_first

    monkeypatch.setattr(codex_runtime, "has_pending_or_live", lambda _sid: True)
    monkeypatch.setattr(codex_runtime, "stop", stop)
    await stop_turn_for_cause(SID, working.identity.turn_id)
    await _settle_stop_work()

    assert _turn(working.db) == ("cancelled", PLAN_LIMIT_REASON)
    [cause] = working.db.execute(
        "SELECT json_extract(metadata,'$.cause') FROM messages WHERE id=?",
        (continue_message_id(working.identity.turn_id),),
    ).fetchone()
    assert cause == PLAN_LIMIT_REASON
    assert working.identity.turn_id not in stop_causes._USER_STOPS


@pytest.mark.asyncio
async def test_a_plan_limit_that_ends_a_stopped_turn_does_not_bring_the_agent_back(working, monkeypatch):
    """The Stop's own save failed, so the plan limit's Stop is what ends the Turn."""
    import ws
    from infra.plan_limit_continue import continue_message_id
    from infra.thread_driver import admit_input
    from ws import stop_control

    commit = stop_control._commit_stop_terminal

    def refused(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(stop_control, "_commit_stop_terminal", refused)
    with pytest.raises(RuntimeError, match="locked"):
        await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    admit_input(
        SID, role="user", content="unsent", intent="apply_now", message_id="unsent",
        turn_id="turn-unsent", boot_epoch="test-boot", admitted_at="t", db=working.db,
    )
    working.db.execute("UPDATE messages SET active_turn_id=? WHERE id='unsent'", (working.identity.turn_id,))
    working.db.commit()

    monkeypatch.setattr(stop_control, "_commit_stop_terminal", commit)
    await stop_control.stop_turn_for_cause(SID, working.identity.turn_id)
    await _settle_stop_work()

    assert _turn(working.db) == ("cancelled", "stopped")
    assert tuple(working.db.execute(
        "SELECT delivery_state,delivery_error FROM messages WHERE id='unsent'",
    ).fetchone()) == ("cancelled", None)
    assert working.db.execute(
        "SELECT 1 FROM messages WHERE id=?", (continue_message_id(working.identity.turn_id),),
    ).fetchone() is None
    assert working.db.execute("SELECT COUNT(*) FROM active_turns WHERE status='running'").fetchone()[0] == 0
    assert await _wakes(working.db) == [[], [], []]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending,stored,wakes", [
    ("cancelled", "stopped", []),
    ("completed", None, [REMINDER, WATCHDOG]),
])
async def test_a_stop_whose_save_fails_is_remembered_until_the_turn_ends(
    working, monkeypatch, ending, stored, wakes,
):
    """The runtime was asked before the save, so it may still commit the cancel."""
    import ws
    from core.turn_core import persist_turn_terminal
    from ws import stop_control

    def refused(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(stop_control, "_commit_stop_terminal", refused)
    with pytest.raises(RuntimeError, match="locked"):
        await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    assert _turn(working.db) == ("running", None)

    persist_turn_terminal(working.identity.turn_id, ending, db=working.db)
    working.db.commit()

    assert _turn(working.db) == (ending, stored)
    assert working.identity.turn_id not in stop_causes._USER_STOPS
    assert (await _wakes(working.db, minutes=(61,)))[0] == wakes


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_commits_first", [True, False])
@pytest.mark.parametrize("event", [REMINDER, WATCHDOG])
async def test_a_wake_queued_before_the_stop_starts_no_turn(
    working, monkeypatch, event, runtime_commits_first,
):
    """Whichever terminal is first claims the next input, so the wake must be gone by then."""
    import ws
    from automation.continuation import runner, validity
    from core.turn_core import persist_turn_terminal
    from infra.thread_driver import admit_input
    from subagents import codex_runtime

    async def queue(thread_id, name, summary, details):
        if name != event:
            return False
        admit_input(
            thread_id, role="system", content=summary, intent="apply_now", message_id="queued-wake",
            turn_id="turn-wake", boot_epoch="test-boot", admitted_at="t",
            continuation=validity.condition_for_event(name, details), db=working.db,
        )
        return True

    due = datetime.now(timezone.utc) + timedelta(minutes=61)
    await runner.sweep(due.isoformat(), db=working.db, deliver=queue)
    working.db.commit()
    queued = "SELECT delivery_state FROM messages WHERE id='queued-wake'"
    assert working.db.execute(queued).fetchone()[0] == "queued"

    async def stop(*_args, **_kwargs):
        if runtime_commits_first:
            persist_turn_terminal(working.identity.turn_id, "cancelled", db=working.db)
            working.db.commit()
        return runtime_commits_first

    monkeypatch.setattr(codex_runtime, "has_pending_or_live", lambda _sid: True)
    monkeypatch.setattr(codex_runtime, "stop", stop)
    await ws._do_stop(USER, SID, None, None, working.identity.turn_id)
    await _settle_stop_work()

    assert working.db.execute(queued).fetchone()[0] == "cancelled"
    assert working.db.execute("SELECT COUNT(*) FROM active_turns WHERE status='running'").fetchone()[0] == 0
