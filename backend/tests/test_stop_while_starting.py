"""A Stop that lands while a chat is still starting, before its first message reaches the provider.

The message has one ending that every reader agrees on: a plan limit puts it back in the queue, a
person's Stop cancels it, and whoever sent it is told which. The sends, the start, the Stop and the
settlement are real; the provider process is a stand-in and each start is held at one point.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from cc_runtime_fixtures import fake_claude  # noqa: F401 - shared process fixture
from test_feed_account_check_off_event_loop import (  # noqa: F401 - shared check fixture
    HANG_GUARD,
    _until,
    check,
)
from test_stop_during_first_check_by_sender import (  # noqa: F401 - shared send fixtures
    NOT_DELIVERED,
    _send_as_agent,
    first_check,
)
from tests.background_tasks_helpers import drained  # noqa: F401 - shared fixture

POINTS = ["prepare", "fenced", "start", "bind", "fit"]
# A Stop gives the runtime a bounded time to end the Turn, then saves the end itself.
FIRST = ["stop saves first", "start goes on first"]
# The sent message and any copy of it. The stand-in's reply repeats the text, so the role tells them apart.
SENT = "thread_id='main-1' AND role='user' AND content LIKE '%hello%'"


def _account_used(percent: int) -> None:
    """Save the account's usage, as the app does before a plan limit stops its Turns and when it lifts."""
    from connections import claude_usage
    from vendor_account_fixtures import default_id, receipt_of

    reset = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    claude_usage.apply_usage_response(
        {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": percent, "resets_at": reset}}},
        receipt=receipt_of("claude-code", default_id("claude-code")),
    )


def _hold(monkeypatch, point: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first Claude Code start that reaches ``point`` until the second event is set."""
    from infra import thread_execution
    from subagents import cc_accept, cc_feed, cc_stream

    owner, name = {
        "prepare": (thread_execution, "_prepare_batch"),
        "fenced": (thread_execution, "_dispatch_prepared"),
        "start": (cc_stream.CCStreamSession, "start"),
        "bind": (cc_accept, "_admit_turn"),
        "fit": (cc_feed, "_maintain_initial_boundary"),
    }[point]
    real, entered, release = getattr(owner, name), asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)
    return entered, release


async def _person_stop(turn_id: str):
    from ws.stop_control import do_stop

    return await do_stop({"id": "steve"}, "main-1", None, None, turn_id, owns_thread_fn=AsyncMock(return_value=True))


async def _limit_stop(turn_id: str):
    from ws.stop_control import stop_turn_for_cause

    return await stop_turn_for_cause("main-1", turn_id)


def _hello(db):
    return db.execute(f"SELECT delivery_state,seq,target_model FROM messages WHERE {SENT}").fetchone()


def _turn_ended(db, turn_id: str) -> bool:
    return db.execute("SELECT status FROM active_turns WHERE id=?", (turn_id,)).fetchone()[0] != "running"


@pytest.fixture
def shown(monkeypatch):
    """Whether an open chat was last told what is saved for its message."""
    from infra import state

    last: dict[str, dict] = {}
    real = state.broadcast_to_thread

    def record(thread_id, payload, **kwargs):
        for message in payload.get("messages") or [payload.get("message")]:
            if message and message.get("delivery_revision", 0) >= last.get(message["id"], {}).get("delivery_revision", 0):
                last[message["id"]] = message
        return real(thread_id, payload, **kwargs)

    def as_saved(db) -> bool:
        row = db.execute(
            f"SELECT id,delivery_state,write_outcome,delivery_revision FROM messages WHERE {SENT}").fetchone()
        return {key: last.get(row["id"], {}).get(key) for key in row.keys()} == dict(row)

    monkeypatch.setattr(state, "broadcast_to_thread", record)
    return as_saved


@pytest.fixture
def starting(main_db, first_check, monkeypatch):  # noqa: F811
    """Start a send, hold it at a point, stop its Turn, and let the start go on before or after the Stop saves."""
    async def run(
        point: str, *stops, first: str = FIRST[0], before_stop=lambda: None, before_release=lambda: True,
        once_stopped=AsyncMock(),
    ) -> str:
        from core import stop_causes
        from infra import app_loop
        from subagents import live_registry

        monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())  # the app sets this at startup
        first_check.held = False
        first_check.release.set()
        entered, release = _hold(monkeypatch, point)
        call = _send_as_agent(main_db)
        await asyncio.wait_for(entered.wait(), HANG_GUARD)
        turn_id = main_db.execute("SELECT id FROM active_turns WHERE thread_id='main-1'").fetchone()["id"]
        before_stop()
        if first == FIRST[0]:
            monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)
        asked = []
        for stop in stops:  # each is asked before the one ahead of it has finished
            asked.append(asyncio.create_task(stop(turn_id)))
            await _until(lambda: stop_causes.being_stopped(turn_id) or _turn_ended(main_db, turn_id))
        if first == FIRST[0]:
            await _until(lambda: _turn_ended(main_db, turn_id) and before_release())
        await once_stopped()
        release.set()
        await asyncio.wait({call, *asked}, timeout=HANG_GUARD)
        assert call.done() and not call.cancelled()
        return call.result()

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("first", FIRST)
@pytest.mark.parametrize("point", POINTS)
async def test_a_plan_limit_returns_the_message_to_the_queue_and_it_runs_once_the_limit_lifts(
    main_db, starting, shown, drained, point, first,  # noqa: F811
):
    answer = await starting(point, _limit_stop, first=first, before_stop=lambda: _account_used(100))

    assert not answer.startswith("Error"), answer
    assert _hello(main_db)["delivery_state"] == "queued"
    await _until(lambda: shown(main_db))
    _account_used(10)
    await _until(lambda: _hello(main_db)["delivery_state"] == "delivered")


@pytest.mark.asyncio
@pytest.mark.parametrize("stops", [(_person_stop,), (_limit_stop, _person_stop), (_person_stop, _limit_stop)])
@pytest.mark.parametrize("first", FIRST)
@pytest.mark.parametrize("point", POINTS)
async def test_a_persons_stop_cancels_the_message_and_says_so(
    main_db, starting, shown, drained, point, first, stops,  # noqa: F811
):
    answer = await starting(point, *stops, first=first)

    assert answer.startswith(NOT_DELIVERED), answer
    assert _hello(main_db)["delivery_state"] == "cancelled"
    await _until(lambda: shown(main_db))


@pytest.mark.asyncio
@pytest.mark.parametrize("copy_saved", [
    "before the start gives up", "after the message is back in the queue", "after the message was delivered"])
@pytest.mark.parametrize("point", POINTS[1:])  # before the write is fenced, the message never shows as uncertain
async def test_a_message_retried_while_uncertain_is_delivered_once(
    main_db, starting, monkeypatch, drained, point, copy_saved,  # noqa: F811
):
    from api.thread_inbox_actions import retry_thread_delivery_now
    from infra import send_service

    real, pressed, go_on, presses = send_service.send_thread_input, asyncio.Event(), asyncio.Event(), []

    async def held(*args, **kwargs):
        pressed.set()
        await go_on.wait()
        return await real(*args, **kwargs)

    async def press_retry():
        sent = main_db.execute(f"SELECT id FROM messages WHERE {SENT}").fetchone()
        monkeypatch.setattr(send_service, "send_thread_input", held)
        presses.append(asyncio.create_task(retry_thread_delivery_now("main-1", sent["id"], "steve")))
        await asyncio.wait_for(pressed.wait(), HANG_GUARD)
        if copy_saved.startswith("before"):
            go_on.set()
            await asyncio.wait_for(presses[0], HANG_GUARD)

    def states():
        return sorted(row[0] for row in main_db.execute(
            f"SELECT delivery_state FROM messages WHERE {SENT}"))

    await starting(point, _limit_stop, before_stop=lambda: _account_used(100), once_stopped=press_retry)
    if copy_saved.endswith("delivered"):
        _account_used(10)
        await _until(lambda: "delivered" in states())
    go_on.set()
    assert (await asyncio.wait_for(presses[0], HANG_GUARD))["retried"] is True

    if not copy_saved.endswith("delivered"):
        waiting = states()
        assert waiting.count("queued") == 1, waiting
        _account_used(10)
        await _until(lambda: "delivered" in states())
    assert states().count("delivered") == 1 and "queued" not in states()


@pytest.mark.asyncio
@pytest.mark.parametrize("point", POINTS[1:])  # before the write is fenced, the message itself holds the switch back
async def test_a_message_returned_after_a_model_switch_took_effect_runs_on_the_new_model(
    main_db, starting, drained, point,  # noqa: F811
):
    """A switch waiting for the Turn takes effect once the Stop ends it, before the start gives its message back."""
    from infra.input_admission import accept_thread_input
    from infra.model_switches import request_switch

    accept_thread_input("main-1", role="system", content="note", intent="queue_after_turn", message_id="note",
                        metadata={"type": "context_event", "event_type": "note", "event_disposition": "passive"},
                        db=main_db)

    def limit_with_a_switch_waiting():
        _account_used(100)
        request_switch("main-1", "claude-code/sonnet", operation_id="switch-1", requested_at="t2", db=main_db)

    def switched():
        thread = main_db.execute("SELECT model,switch_status FROM threads WHERE id='main-1'").fetchone()
        return tuple(thread) == ("claude-code/sonnet", None)

    answer = await starting(point, _limit_stop, before_stop=limit_with_a_switch_waiting, before_release=switched)

    assert not answer.startswith("Error"), answer
    returned = main_db.execute(
        f"SELECT delivery_state,seq,target_model FROM messages WHERE (thread_id='main-1' AND id='note') OR ({SENT})")
    assert [tuple(row) for row in returned] == [("queued", None, "claude-code/sonnet")] * 2
    _account_used(10)
    await _until(lambda: _hello(main_db)["delivery_state"] == "delivered")


@pytest.mark.asyncio
@pytest.mark.parametrize("point", POINTS)
async def test_a_start_that_looks_just_after_the_stop_saved_still_returns_the_message(
    main_db, starting, monkeypatch, drained, point,  # noqa: F811
):
    """The Turn's end is saved a moment before the Stop's mark is cleared; here the start looks in between."""
    from infra import thread_driver
    from ws import stop_control

    for owner in (thread_driver, stop_control):  # whichever of them saves the end clears the mark
        monkeypatch.setattr(owner, "clear_stop", lambda _turn_id: None)
    answer = await starting(point, _limit_stop, before_stop=lambda: _account_used(100))

    assert not answer.startswith("Error"), answer
    assert _hello(main_db)["delivery_state"] == "queued"


@pytest.mark.asyncio
async def test_a_start_that_outlives_its_turn_leaves_the_next_turn_alone(
    main_db, first_check, monkeypatch, drained,  # noqa: F811
):
    """The running Claude process already serves the next message when the stopped start wakes from its re-render."""
    from infra import app_loop
    from infra.send_service import send_thread_input
    from subagents import live_registry
    from subagents.cc_feed_transition import CCFeedTransition
    from subagents.cc_runtime_state import _LIVE

    def send(key):
        row = dict(main_db.execute("SELECT * FROM threads WHERE id='main-1'").fetchone())
        return asyncio.create_task(send_thread_input("main-1", row, key, input_id=key, native_mode="event"))

    def state(key):
        row = main_db.execute("SELECT delivery_state FROM messages WHERE id=?", (key,)).fetchone()
        return row and row[0]

    def open_turn():
        row = main_db.execute("SELECT id FROM active_turns WHERE thread_id='main-1' AND status='running'").fetchone()
        return row and row[0]

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    first_check.held = False
    first_check.release.set()
    await asyncio.wait_for(send("warm"), HANG_GUARD)
    await _until(lambda: state("warm") == "delivered" and open_turn() is None and not _LIVE.get("main-1").turn_active)
    warm = _LIVE.get("main-1")

    real, entered, release = CCFeedTransition.refresh_current_context, asyncio.Event(), asyncio.Event()

    async def held(self, *args, **kwargs):
        if entered.is_set():
            return await real(self, *args, **kwargs)
        refreshed = await real(self, *args, **kwargs)
        entered.set()
        await release.wait()
        return refreshed

    monkeypatch.setattr(CCFeedTransition, "refresh_current_context", held)
    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)
    late = send("late")
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    stopped = open_turn()
    at_boundary, go_on = _hold(monkeypatch, "fit")
    following = send("next")
    await _until(lambda: state("next") == "queued")
    await _person_stop(stopped)
    await asyncio.wait_for(at_boundary.wait(), HANG_GUARD)
    running = open_turn()
    assert running not in (None, stopped) and _LIVE.get("main-1") is warm
    release.set()
    await asyncio.wait({late}, timeout=HANG_GUARD)

    assert warm.corsia_turn.turn_id == running
    go_on.set()
    await asyncio.wait({following}, timeout=HANG_GUARD)
    await _until(lambda: state("next") == "delivered" and open_turn() is None)
    assert state("late") == "cancelled"
