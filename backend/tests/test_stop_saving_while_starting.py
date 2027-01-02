"""A Stop that comes, or is still being saved, while the start it stops looks for it.

The Stop has no running runtime to tell yet. The start must find the Stop by itself, by its mark or by its saved
end, at every moment of that look: otherwise the message goes to the provider after its Turn was stopped.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from cc_runtime_fixtures import fake_claude  # noqa: F401 - shared process fixture
from test_feed_account_check_off_event_loop import HANG_GUARD, _until, check  # noqa: F401 - shared check fixture
from test_stop_during_first_check_by_sender import (  # noqa: F401 - shared send fixture
    NOT_DELIVERED,
    _send_as_agent,
    first_check,
)
from test_stop_while_starting import _hello, _person_stop
from test_stop_while_starting_codex import codex  # noqa: F401 - shared chat fixture
from test_stop_while_starting_native import _person_stop as _native_stop
from test_stop_while_starting_native import native  # noqa: F401 - shared chat fixture
from tests.background_tasks_helpers import drained  # noqa: F401 - shared fixture

BEFORE_COMMIT = "the start looks before the save commits"
DURING_LOOK = "the save commits while the start is looking"
COMES_DURING_LOOK = "the Stop comes while the start is looking and saves after"
ALL_DURING_LOOK = "the Stop comes and saves while the start is looking"
START_SAVES_FIRST = "the start finds the Stop and saves the end before the Stop does"
ORDERS = [BEFORE_COMMIT, DURING_LOOK, COMES_DURING_LOOK, ALL_DURING_LOOK, START_SAVES_FIRST]


async def _race(monkeypatch, order: str, binder, send, stop, turn_id) -> asyncio.Task:
    """Send a message and stop its Turn, with the first start through ``binder`` and the Stop's save in one order.

    The Stop's return is held until the send has its answer, so nothing the Stop does after its save can help.
    In every order this Stop is what ended the Turn, whichever side saved the end, and its receipt says so.
    """
    from core import stop_causes, turn_core
    from subagents import live_registry
    from ws import stop_control

    entered = asyncio.Event()
    ended, read_running, marked, looked, saved, answered, start_saved = (threading.Event() for _ in range(7))
    bind, read = binder.bind_preadmitted_turn, turn_core._require_open_turn
    settle, commit = turn_core.persist_turn_settlement, stop_control._commit_stop_terminal
    mark = stop_control.mark_stop

    async def held_bind(thread_id, identity, *runtime):
        if entered.is_set():
            return await bind(thread_id, identity, *runtime)
        entered.set()
        if order == BEFORE_COMMIT:
            await _until(ended.is_set)
        elif order in (DURING_LOOK, START_SAVES_FIRST):
            await _until(lambda: stop_causes.being_stopped(identity.turn_id))
        try:
            await bind(thread_id, identity, *runtime)
        finally:
            looked.set()

    def held_read(thread_id, identity):
        read(thread_id, identity)
        if order == BEFORE_COMMIT or read_running.is_set():
            return
        read_running.set()
        if order == COMES_DURING_LOOK:
            assert marked.wait(HANG_GUARD)
        else:
            looked.set()
            assert saved.wait(HANG_GUARD)

    def seen_mark(*args):
        stop = mark(*args)
        marked.set()
        return stop

    def held_settle(*args, **kwargs):
        settlement = settle(*args, **kwargs)
        if kwargs.get("db") is not None and not ended.is_set():  # the Stop's own write, not yet committed
            ended.set()
            assert looked.wait(HANG_GUARD)
        elif kwargs.get("db") is None:  # the start's own write, now committed
            start_saved.set()
        return settlement

    def held_commit(*args, **kwargs):
        assert order == BEFORE_COMMIT or looked.wait(HANG_GUARD)
        assert order != START_SAVES_FIRST or start_saved.wait(HANG_GUARD)
        result = commit(*args, **kwargs)
        saved.set()
        assert answered.wait(HANG_GUARD)
        return result

    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)  # the held start keeps its lock
    monkeypatch.setattr(binder, "bind_preadmitted_turn", held_bind)
    monkeypatch.setattr(turn_core, "_require_open_turn", held_read)
    monkeypatch.setattr(turn_core, "persist_turn_settlement", held_settle)
    monkeypatch.setattr(stop_control, "_commit_stop_terminal", held_commit)
    monkeypatch.setattr(stop_control, "mark_stop", seen_mark)

    call = send()
    call.add_done_callback(lambda _call: answered.set())
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    if order in (COMES_DURING_LOOK, ALL_DURING_LOOK):
        await _until(read_running.is_set)
    stopping = asyncio.create_task(stop(turn_id()))
    await asyncio.wait({call, stopping}, timeout=HANG_GUARD)
    assert call.done() and not call.cancelled()
    assert stopping.result().outcome == "stopped"
    return call


async def _agents_message(monkeypatch, order: str, binder, db) -> str:
    """What the sending agent is told."""
    def turn_id():
        return db.execute("SELECT id FROM active_turns WHERE thread_id='main-1'").fetchone()["id"]

    call = await _race(monkeypatch, order, binder, lambda: _send_as_agent(db), _person_stop, turn_id)
    return call.result()


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ORDERS)
async def test_claude_code_never_gets_the_message(
    main_db, first_check, monkeypatch, drained, order,  # noqa: F811
):
    from infra import app_loop
    from subagents import cc_accept

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())  # the app sets this at startup
    first_check.held = False
    first_check.release.set()

    answer = await _agents_message(monkeypatch, order, cc_accept, main_db)

    assert answer.startswith(NOT_DELIVERED), answer
    assert _hello(main_db)["delivery_state"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ORDERS)
async def test_codex_never_gets_the_message(main_db, codex, monkeypatch, drained, order):  # noqa: F811
    from subagents import codex_turn_settlement

    monkeypatch.setattr(codex, "_LOOP", asyncio.get_running_loop())

    answer = await _agents_message(monkeypatch, order, codex_turn_settlement, main_db)

    assert answer.startswith(NOT_DELIVERED), answer
    assert _hello(main_db)["delivery_state"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ORDERS)
async def test_corsias_own_runtime_never_gets_the_message(native, monkeypatch, drained, order):  # noqa: F811
    from infra.send_types import StoppedBeforeWrite
    from ws import turn

    call = await _race(monkeypatch, order, turn, lambda: native.send("first"), _native_stop,
                       lambda: native.open_turn()["id"])

    assert isinstance(call.exception(), StoppedBeforeWrite)
    assert native.state("first") == "cancelled"
