"""A Stop that lands while CORSIA's own runtime is still starting a Turn.

The harness starts are covered in ``test_stop_while_starting.py``; here the runtime is bound inside this
process, so a start that outlives its Turn could also take the place of the Turn that followed it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_feed_account_check_off_event_loop import HANG_GUARD, _until
from test_native_predispatch_ownership import _capture_frames, _render_matching_prefix
from tests.background_tasks_helpers import drained  # noqa: F401 - shared fixture

CHAT = "warm-thread"


@pytest.fixture
async def native(isolated_db, monkeypatch, tmp_path):
    """A chat on a native model whose provider answers at once, or waits to be stopped while ``hold`` is set."""
    from core import native_turn_runtime
    from infra import app_loop, thread_execution
    from infra.database import get_db
    from infra.input_render import PreparedBatch
    from infra.send_service import send_thread_input
    from llm.resolution import resolve_execution_target

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())  # the app sets this at startup
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,model,created_at,updated_at) "
               "VALUES (?,'user-1','anthropic/claude-3-5-sonnet','t0','t0')", (CHAT,))
    db.commit()
    thread = dict(db.execute("SELECT * FROM threads WHERE id=?", (CHAT,)).fetchone())
    target = resolve_execution_target(thread["model"])
    context = await _render_matching_prefix(monkeypatch, tmp_path, target)
    _capture_frames(monkeypatch, target)
    chat = SimpleNamespace(db=db, hold=False, running=asyncio.Event())

    async def prepare(batch, **_kwargs):
        return PreparedBatch(thread, target, "native", False, "hello", None, [], None, context, None, {}, batch=batch)

    async def provider(**kwargs):
        if not kwargs["cancel_event"].is_set():
            await kwargs["on_provider_response"]()
            if not chat.hold:
                await kwargs["on_step"]("turn_complete", {})
                return
            chat.running.set()
            await kwargs["cancel_event"].wait()
        await kwargs["on_step"]("turn_cancelled", {})

    monkeypatch.setattr(thread_execution, "persist_prepared_installed_context", lambda *_a: None)
    monkeypatch.setattr(thread_execution, "record_dispatch_manifest", lambda *_a: None)
    monkeypatch.setattr(thread_execution, "_prepare_batch", prepare)
    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", provider)

    chat.send = lambda key: asyncio.create_task(send_thread_input(
        CHAT, thread, "hello", input_id=key, native_mode="ws", ws=object(), user={"id": "user-1"}))
    chat.state = lambda key: db.execute("SELECT delivery_state FROM messages WHERE id=?", (key,)).fetchone()[0]
    chat.open_turn = lambda: db.execute("SELECT id FROM active_turns WHERE status='running'").fetchone()
    yield chat
    db.close()


def _hold(monkeypatch, point: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first start that reaches ``point`` until the second event is set.

    ``checked`` holds it with its first answer in hand that its Turn is still open.
    """
    from core import turn_core
    from infra import thread_execution
    from ws import turn

    owner, name = {"fenced": (thread_execution, "_dispatch_prepared"), "bind": (turn, "bind_preadmitted_turn"),
                   "checked": (turn_core, "run_in_db")}[point]
    real, entered, release = getattr(owner, name), asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        if entered.is_set() or (point == "checked" and args[0] is not turn_core._require_open_turn):
            return await real(*args, **kwargs)
        if point == "checked":
            answer = await real(*args, **kwargs)
        entered.set()
        await release.wait()
        return answer if point == "checked" else await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)
    return entered, release


async def _person_stop(turn_id: str):
    from ws.stop_control import do_stop

    return await do_stop({"id": "user-1"}, CHAT,
                         turn_id, owns_thread_fn=AsyncMock(return_value=True))


async def _limit_stop(turn_id: str):
    from ws.stop_control import stop_turn_for_cause

    return await stop_turn_for_cause(CHAT, turn_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop, ends", [(_person_stop, "cancelled"), (_limit_stop, "delivered")])
@pytest.mark.parametrize("point", ["fenced", "bind", "checked"])
async def test_the_message_ends_as_its_stop_says(native, monkeypatch, drained, point, stop, ends):  # noqa: F811
    """No limit is in force here, so a message returned to the queue runs at once."""
    from infra.send_types import StoppedBeforeWrite
    from subagents import live_registry

    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)  # a held start can't be joined
    entered, release = _hold(monkeypatch, point)
    send = native.send("first")
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    await stop(native.open_turn()["id"])
    release.set()
    await asyncio.wait({send}, timeout=HANG_GUARD)

    assert isinstance(send.exception(), StoppedBeforeWrite if ends == "cancelled" else type(None))
    await _until(lambda: native.state("first") == ends)


@pytest.mark.asyncio
@pytest.mark.parametrize("point", ["bind", "checked"])
async def test_a_start_that_outlives_its_turn_leaves_the_next_turn_alone(
    native, monkeypatch, drained, point,  # noqa: F811
):
    """The next message is already running when the stopped start wakes; that Turn must stay stoppable."""
    from infra import state

    entered, release = _hold(monkeypatch, point)
    native.hold = True
    first = native.send("first")
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    stopped = native.open_turn()["id"]
    second = native.send("second")
    await _until(lambda: native.db.execute("SELECT 1 FROM messages WHERE id='second'").fetchone() is not None)
    await _person_stop(stopped)
    await asyncio.wait_for(native.running.wait(), HANG_GUARD)
    running = native.open_turn()["id"]
    release.set()
    await asyncio.wait({first}, timeout=HANG_GUARD)

    assert running != stopped
    assert state._active_turns[CHAT].turn_identity.turn_id == running
    await _person_stop(running)
    await asyncio.wait({second}, timeout=HANG_GUARD)
    assert native.open_turn() is None


@pytest.mark.asyncio
async def test_a_stop_pressed_before_the_bind_and_authorised_after_it_tells_the_start(
    native, monkeypatch, drained,  # noqa: F811
):
    """The runtime binds, and passes its own look for a Stop, while the Stop still waits for its ownership check."""
    import ws
    from core import native_turn_runtime
    from infra import state
    from subagents import live_registry
    from ws import stop_control

    entered, release = _hold(monkeypatch, "bind")
    asked, owned, preparing, go_on = (asyncio.Event() for _ in range(4))
    told: list[bool] = []
    provider, commit = native_turn_runtime.run_turn_with_steps, stop_control._commit_stop_terminal

    async def owns(_user, _thread_id):
        asked.set()
        await owned.wait()
        return True

    async def held_provider(**kwargs):
        preparing.set()
        await go_on.wait()
        await provider(**kwargs)

    def seen_commit(*args, **kwargs):
        told.append(state._active_turns[CHAT].is_set())
        return commit(*args, **kwargs)

    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)  # the held start can't be joined
    monkeypatch.setattr(ws, "_owns_thread", owns)
    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", held_provider)
    monkeypatch.setattr(stop_control, "_commit_stop_terminal", seen_commit)

    send = native.send("first")
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    ws._handle_stop({"id": "user-1"}, CHAT, native.open_turn()["id"])
    await asyncio.wait_for(asked.wait(), HANG_GUARD)
    release.set()
    await asyncio.wait_for(preparing.wait(), HANG_GUARD)
    owned.set()
    await _until(lambda: bool(told))
    go_on.set()
    await asyncio.wait({send}, timeout=HANG_GUARD)

    assert told[0], "the Stop was saved before the running start was told"
    await _until(lambda: native.state("first") == "cancelled")


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [_person_stop, _limit_stop])
async def test_a_stop_while_the_request_is_unanswered_leaves_the_message_uncertain(
    native, monkeypatch, drained, stop,  # noqa: F811
):
    """The request went out, so the Turn that ends later has no proof that the provider never got the message."""
    from core import agent, native_turn_runtime, turn_provider_call, turns
    from infra import state
    from subagents import live_registry

    sent, release = asyncio.Event(), asyncio.Event()

    async def request(**_kwargs):
        sent.set()
        while not release.is_set():  # it ends only once the Stop has saved
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass
        raise asyncio.CancelledError

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", turns.run_turn_with_steps)
    monkeypatch.setattr(turn_provider_call, "chat_completion", request)
    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)
    (await agent.get_agent()).max_iterations = 1
    send = native.send("first")
    await asyncio.wait_for(sent.wait(), HANG_GUARD)
    turn = state._active_turn_tasks[CHAT]
    await stop(native.open_turn()["id"])
    assert native.state("first") == "ambiguous"
    release.set()
    await asyncio.wait({send, turn}, timeout=HANG_GUARD)

    assert turn.done() and native.state("first") == "ambiguous"
