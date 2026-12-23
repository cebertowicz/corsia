"""A backend shutdown keeps a claimed input that was never written to a provider (#4406).

Each test claims a real Turn, shuts down as the lifespan does (see ``_shut_down``), then
runs the real startup recovery. Only the point where the drive is held is replaced.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from loguru import logger

from infra.background_tasks import drain, track_background_task
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401

THREAD = "claimed-thread"
MODEL = "anthropic/claude-3-5-sonnet"


@pytest.fixture
def thread(isolated_db, monkeypatch):
    """One idle thread, with nothing broadcast."""
    from infra import state
    from infra.database import get_db

    for name in ("broadcast_event", "broadcast_to_user", "broadcast_to_thread"):
        monkeypatch.setattr(state, name, lambda *_args: None)
    monkeypatch.setattr(state, "owner_broadcast", lambda *_args: lambda _frame: None)
    db = get_db()
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
        (THREAD, "user-1", MODEL, "t0", "t0"),
    )
    db.commit()
    row = dict(db.execute("SELECT * FROM threads WHERE id=?", (THREAD,)).fetchone())
    db.close()
    return row


def _queue(message_id: str = "claimed-input", *, seq: int = 1, intent: str | None = None) -> None:
    from infra.database import get_db

    db = get_db()
    db.execute(
        "INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state,"
        "input_order,delivery_intent,target_model,target_execution_epoch) "
        "SELECT ?,id,'user','x','t',?,'queued',?,?,model,execution_epoch FROM threads WHERE id=?",
        (message_id, seq, seq, intent, THREAD),
    )
    db.commit()
    db.close()


def _state() -> tuple[tuple, list[str]]:
    """The one input's (delivery_state, write_outcome, owned) and every Turn's status."""
    from infra.database import get_db

    db = get_db()
    try:
        message = tuple(db.execute(
            "SELECT delivery_state,write_outcome,active_turn_id IS NOT NULL FROM messages "
            "WHERE thread_id=? AND input_order IS NOT NULL", (THREAD,),
        ).fetchone())
        turns = [str(row[0]) for row in db.execute(
            "SELECT status FROM active_turns WHERE thread_id=? ORDER BY turn_order", (THREAD,),
        )]
        return message, turns
    finally:
        db.close()


def _inputs() -> list[tuple[str, str, str]]:
    """Every input's (id, delivery_state, owning Turn), in order."""
    from infra.database import get_db

    db = get_db()
    try:
        return [tuple(row) for row in db.execute(
            "SELECT id,delivery_state,active_turn_id FROM messages "
            "WHERE thread_id=? AND input_order IS NOT NULL ORDER BY input_order", (THREAD,),
        )]
    finally:
        db.close()


def _running_turn() -> str:
    from infra.database import get_db

    db = get_db()
    try:
        return str(db.execute(
            "SELECT id FROM active_turns WHERE thread_id=? AND status='running'", (THREAD,),
        ).fetchone()[0])
    finally:
        db.close()


def _recovery_registrations() -> list[tuple[str, str]]:
    from infra.database import get_db

    db = get_db()
    try:
        return [tuple(row) for row in db.execute("SELECT turn_id,reason FROM restart_wake_registrations")]
    finally:
        db.close()


async def _shut_down() -> None:
    """Forget the loop, stop Native owners and drain, in the order ``lifespan`` does.

    ``lifespan`` also stops the Claude Code and Codex runtimes before it drains. These
    drives start neither, so that step is left out.
    """
    import infra.app_loop as app_loop
    from app_shutdown_native import shutdown_native_turns

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    await shutdown_native_turns(logger)
    await drain()


def _next_startup():
    """Recover as a new process does: one that nothing has told to stop."""
    import infra.app_loop as app_loop
    from infra.thread_recovery import recover_threads

    app_loop.capture(asyncio.get_running_loop())
    return recover_threads(
        boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: "next-turn",
    )


def _assert_claimed_again() -> None:
    recovered = _next_startup()
    message, turns = _state()
    assert message == ("queued", None, True)
    assert turns == ["error", "running"]
    assert [settled.successor.turn_id for settled in recovered.settlements] == ["next-turn"]


def _hold(monkeypatch, target: str) -> asyncio.Event:
    """Hold the drive at ``target`` until it is cancelled; the event says it got there."""
    reached = asyncio.Event()

    async def held(*_args, **_kwargs):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(target, held)
    return reached


def _prepared(monkeypatch, row: dict, provider: str) -> None:
    """Prepare any batch at once, so the drive reaches the write fence."""
    from infra import thread_execution
    from infra.input_render import PreparedBatch
    from llm.resolution import resolve_execution_target

    context = SimpleNamespace(messages=[], context_usage={}, tool_definitions=[], context_identity=None)

    async def prepare(batch, **_kwargs):
        return PreparedBatch(
            row, resolve_execution_target(MODEL), provider, False, "x", None, [], None,
            context, None, {}, batch=batch,
        )

    monkeypatch.setattr(thread_execution, "_prepare_batch", prepare)
    monkeypatch.setattr(thread_execution, "persist_prepared_installed_context", lambda *_args: None)
    monkeypatch.setattr(thread_execution, "record_dispatch_manifest", lambda *_args: None)
    monkeypatch.setattr("infra.send_effects.run_batch_accepted_effects", AsyncMock())


async def _drive_thread() -> None:
    from infra.thread_execution import drive_thread

    _queue()
    track_background_task(asyncio.create_task(drive_thread(THREAD)))


async def _drive_plan_wake() -> None:
    from plans.notifications import DeferredMutation, drive_after_response

    _queue()
    drive_after_response(DeferredMutation(result=None, messages=(), drives=(THREAD,)))


async def _drive_event() -> None:
    from events.delivery import deliver_to_thread

    track_background_task(asyncio.create_task(
        deliver_to_thread(THREAD, "automation.test", "A routed event", {"n": 1}),
    ))


async def _drive_download_notice() -> None:
    from llm import local_setup, local_setup_operation as records
    from llm.local_model import LocalModel

    result = {"ok": True}
    records.write(replace(
        records.Operation.for_model(LocalModel("test/qwen", 1024, 32768), "setup", onboarding=True),
        flight_id="flight-1", result=result, downloaded=True,
    ))
    local_setup._flight.onboarding = True
    local_setup._flight.kind = "setup"
    local_setup._flight.downloaded = True
    track_background_task(asyncio.create_task(local_setup._notify_terminal_setup_download(result)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drive", [_drive_thread, _drive_plan_wake, _drive_event, _drive_download_notice],
)
async def test_a_claim_cancelled_by_shutdown_is_claimed_by_the_next_startup(
    thread, drained, monkeypatch, tmp_path, drive,  # noqa: F811
):
    from llm import local_setup
    from onboarding import local_download_wake

    monkeypatch.setattr("infra.config.STATE_ROOT", tmp_path)
    monkeypatch.setattr(local_setup, "_flight", local_setup._Flight())
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda: THREAD)
    monkeypatch.setattr(local_download_wake, "_first_run_rendered", lambda _thread_id: True)
    reached = _hold(monkeypatch, "infra.thread_execution._prepare_batch")

    await drive()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    assert _state() == (("queued", None, True), ["running"])
    await _shut_down()

    assert _state() == (("queued", None, True), ["running"])
    _assert_claimed_again()


@pytest.mark.asyncio
async def test_a_fenced_claim_with_no_write_is_claimed_by_the_next_startup(
    thread, drained, monkeypatch,  # noqa: F811
):
    """The write fence committed, but the adapter never wrote.

    No runtime is live yet here. Once one is, its own shutdown runs before the drain and
    records the fenced write ambiguous, so that message is not sent again.
    """
    _prepared(monkeypatch, thread, "codex")
    reached = _hold(monkeypatch, "infra.send_dispatch.dispatch")

    await _drive_thread()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    await _shut_down()

    assert _state() == (("queued", None, True), ["running"])
    _assert_claimed_again()


@pytest.mark.asyncio
async def test_a_checkpoint_ending_after_the_stop_began_starts_no_turn(
    thread, drained, monkeypatch,  # noqa: F811
):
    """Its completion wake drives the thread; a Turn claimed then would lose its message (#4622)."""
    import infra.app_loop as app_loop
    from core import checkpoint_runtime

    _prepared(monkeypatch, thread, "codex")
    reached = _hold(monkeypatch, "infra.send_dispatch.dispatch")
    app_loop.capture(asyncio.get_running_loop())
    app_loop.begin_shutdown()
    _queue()
    await checkpoint_runtime._notify_completion(SimpleNamespace(id="checkpoint", thread_id=THREAD, status="failed"))
    (wake,) = checkpoint_runtime._wakes
    writing = asyncio.create_task(reached.wait())
    await asyncio.wait({wake, writing}, timeout=_HANG_GUARD_SECONDS, return_when=asyncio.FIRST_COMPLETED)
    writing.cancel()

    assert wake.done() and not reached.is_set()  # no provider write began
    assert _state() == (("queued", None, False), [])
    await _shut_down()
    recovered = _next_startup()
    assert _state() == (("queued", None, True), ["running"])
    assert [batch.turn_id for batch in recovered.batches] == ["next-turn"]
    assert recovered.settlements == ()


@pytest.mark.asyncio
async def test_an_unconfirmed_write_stays_ambiguous_and_is_not_sent_again(
    thread, drained, monkeypatch,  # noqa: F811
):
    _prepared(monkeypatch, thread, "codex")
    reached = asyncio.Event()

    async def write_then_wait(_provider, context):
        context.mark_ambiguous()
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("infra.send_dispatch.dispatch", write_then_wait)
    await _drive_thread()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    await _shut_down()

    message, turns = _state()
    assert message[:2] == ("ambiguous", "ambiguous")
    assert turns == ["cancelled"]
    recovered = _next_startup()
    assert (recovered.settlements, recovered.batches) == ((), ())
    assert _state()[0][:2] == ("ambiguous", "ambiguous")


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["accepted", "ambiguous"])
@pytest.mark.parametrize("harness", ["claude-code", "shared-settlement"])
async def test_a_second_message_claimed_into_a_running_turn_is_claimed_by_the_next_startup(
    thread, drained, monkeypatch, harness, first,  # noqa: F811
):
    """The Turn's first message was written; the one claimed at its safe boundary was not."""
    import infra.app_loop as app_loop
    from core.turn_core import settle_turn_terminal
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_inputs import claim_safe_boundary, start_idle_turn
    from infra.thread_input_types import TurnIdentity
    from subagents.cc_runtime_state import _LIVE, _Live
    from subagents.cc_shutdown import shutdown_all

    _queue("first")
    admitted = start_idle_turn(THREAD, turn_id="first-turn", boot_epoch="this-boot", started_at="t1")
    begin_batch_write(admitted, attempt_id="attempt-1", started_at="t1")
    settle_batch_write("attempt-1", outcome=first)
    _queue("second", seq=2, intent="apply_now")
    assert [item.message_id for item in claim_safe_boundary(THREAD, "first-turn").items] == ["second"]

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    if harness == "claude-code":
        live = _Live(
            session=SimpleNamespace(terminate=AsyncMock()), parent_thread_id=None, name="cc",
            corsia_turn=TurnIdentity("first-turn", admitted.turn_order), turn_active=True,
        )
        _LIVE.put(THREAD, live)
        try:
            await shutdown_all()
            assert _LIVE.get(THREAD) is None
        finally:
            _LIVE.pop(THREAD, None)
    else:
        await settle_turn_terminal("first-turn", "cancelled")

    recovered = _next_startup()
    assert _inputs() == [("first", "delivered" if first == "accepted" else "ambiguous", "first-turn"),
                         ("second", "queued", "next-turn")]
    assert [settled.successor.turn_id for settled in recovered.settlements] == ["next-turn"]
    # Claimed once, and only the message that was never written.
    assert [item.message_id for item in recovered.settlements[0].successor.items] == ["second"]
    assert recovered.batches == ()


def _native(monkeypatch, row: dict) -> AsyncMock:
    """Drive the Native runtime around a stand-in loop; returns its terminal publisher."""
    from core import native_turn_runtime

    _prepared(monkeypatch, row, "native")
    published = AsyncMock()
    monkeypatch.setattr(native_turn_runtime, "_publish_terminal_effects", published)
    monkeypatch.setattr("ws.turn.validate_native_target", AsyncMock())
    monkeypatch.setattr("ws.turn.make_provider_params", lambda *_args: {"model": "claude"})
    monkeypatch.setattr("ws.turn.run_post_turn_tasks", AsyncMock())
    monkeypatch.setattr("core.agent.get_agent", AsyncMock(return_value=SimpleNamespace(max_tokens=8192)))
    return published


@pytest.mark.asyncio
async def test_a_native_turn_waiting_to_call_its_model_is_claimed_by_the_next_startup(
    thread, drained, monkeypatch,  # noqa: F811
):
    """The Native Turn owns its delivery by then, and its own shutdown owner stops it."""
    from core import native_turn_runtime
    from infra import state

    published = _native(monkeypatch, thread)
    reached = asyncio.Event()

    async def before_the_model_call(*_args, on_step, cancel_event, **_kwargs):
        reached.set()
        await cancel_event.wait()
        await on_step("turn_cancelled", {})

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", before_the_model_call)
    await _drive_thread()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    await _shut_down()

    assert _state() == (("queued", None, True), ["running"])
    assert THREAD not in state._active_turns and THREAD not in state._active_turn_tasks
    published.assert_not_awaited()  # no "cancelled" for a message that will run
    _assert_claimed_again()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False], ids=["acceptance-saved", "acceptance-not-saved"])
async def test_a_native_turn_whose_response_started_is_not_sent_again(
    thread, drained, monkeypatch, saved,  # noqa: F811
):
    """Once a response starts the model has the message, even if saving that fact fails.

    Saved, the shutdown leaves the Turn for the next startup to end and wake the agent (#4622).
    """
    from core import native_turn_runtime

    published = _native(monkeypatch, thread)
    if not saved:
        def refused(*_args, **_kwargs):
            raise RuntimeError("acceptance not saved")

        monkeypatch.setattr("infra.thread_execution.settle_batch_write", refused)
    reached = asyncio.Event()

    async def during_the_response(*_args, on_provider_response, on_step, cancel_event, **_kwargs):
        try:
            await on_provider_response()
        except RuntimeError:
            assert not saved
        reached.set()
        await cancel_event.wait()
        await on_step("turn_cancelled", {})

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", during_the_response)
    await _drive_thread()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    await _shut_down()

    published.assert_not_awaited()  # only a committed terminal is shown
    if saved:
        assert _state() == (("delivered", "accepted", True), ["running"])
        turn_id = _running_turn()
    recovered = _next_startup()
    message, turns = _state()
    assert message[:2] == (("delivered", "accepted") if saved else ("ambiguous", "ambiguous"))
    assert turns == ["error"]  # one Turn: nothing claimed it again
    assert recovered.batches == ()
    if saved:
        assert _recovery_registrations() == [(turn_id, "restart_recovery")]


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False], ids=["acceptance-saved", "acceptance-not-saved"])
async def test_no_native_tool_runs_before_the_write_is_recorded(monkeypatch, saved):
    """So a request a shutdown cuts off with no write recorded has run no tool.

    The real loop, given a tool call by a provider that never said its response started.
    """
    from core import turns
    from core.turn_iteration import ProviderDeliverySettlementError
    from tests.test_killlist_behaviors import _CeilingAgent, _pin_turn_seams

    order: list[str] = []

    async def run_tools(_agent, _response, messages, *_args, **_kwargs):
        order.append("tools")
        return messages

    async def record_write():
        order.append("write recorded")
        if not saved:
            raise RuntimeError("acceptance not saved")

    _pin_turn_seams(monkeypatch, run_tools)
    turn = turns.run_turn_with_steps(
        _CeilingAgent(max_iterations=1), "go", THREAD, "web", THREAD, AsyncMock(), asyncio.Event(),
        model="omlx@test/model", turn_provider={"uses_streaming": False},
        on_provider_response=record_write,
    )
    if saved:
        await turn
        assert order == ["write recorded", "tools"]
    else:
        with pytest.raises(ProviderDeliverySettlementError):
            await turn
        assert "tools" not in order


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_first", [True, False], ids=["stop-then-shutdown", "shutdown-then-stop"])
async def test_a_persons_stop_in_the_same_window_still_cancels(
    thread, drained, monkeypatch, stop_first,  # noqa: F811
):
    from ws.stop_control import _commit_stop_terminal

    reached = _hold(monkeypatch, "infra.thread_execution._prepare_batch")
    await _drive_thread()
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    turn_id = _running_turn()

    if stop_first:
        _commit_stop_terminal("user-1", THREAD, turn_id)
        await _shut_down()
    else:
        await _shut_down()
        _commit_stop_terminal("user-1", THREAD, turn_id)

    assert _state() == (("cancelled", "proved_no_write", True), ["cancelled"])
    recovered = _next_startup()
    assert (recovered.settlements, recovered.batches) == ((), ())


@pytest.mark.asyncio
async def test_a_cancel_outside_shutdown_still_ends_the_input(
    thread, drained, monkeypatch,  # noqa: F811
):
    """Only a shutdown leaves a cancelled Turn running: nothing else would recover it."""
    from infra.thread_execution import drive_thread

    reached = _hold(monkeypatch, "infra.thread_execution._prepare_batch")
    _queue()
    task = asyncio.create_task(drive_thread(THREAD))
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert _state() == (("cancelled", "proved_no_write", True), ["cancelled"])
