"""What a stop does with the Turn it interrupts, and with the message queued behind it (#4622).

The runtimes' own shutdown and the whole startup recovery pass are real. The provider
processes are stand-ins, and nothing is sent to a model.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from loguru import logger
import pytest

from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401
from tests.test_shutdown_keeps_claimed_input import (  # noqa: F401
    THREAD, _native, _shut_down, thread,
)

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


def _rows(sql: str) -> list[tuple]:
    from infra.database import get_db

    db = get_db()
    try:
        return [tuple(row) for row in db.execute(sql)]
    finally:
        db.close()


def _wakes() -> int:
    """Recovery and resume inputs in the message queue, whatever their state."""
    return _rows("SELECT COUNT(*) FROM messages WHERE json_valid(metadata) AND "
                 "json_extract(metadata,'$.kind') IN ('restart_recovery','restart_resume')")[0][0]


def _send(message_id: str, turn_id: str, *, intent: str = "queue_after_turn", metadata: dict | None = None):
    from infra.thread_driver import admit_input

    return admit_input(THREAD, role="user", content=message_id, intent=intent, message_id=message_id,
                       turn_id=turn_id, boot_epoch="this-boot", admitted_at="t1", metadata=metadata,
                       materialize_passive_digest=False).batch


def _claude_turn(metadata: dict | None = None, outcome: str = "accepted") -> str:
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_input_types import TurnIdentity
    from subagents.cc_runtime_state import _LIVE, _Live

    batch = _send("first", "stopped-turn", intent="apply_now", metadata=metadata)
    begin_batch_write(batch, attempt_id="write", started_at="t1")
    settle_batch_write("write", outcome=outcome)
    _LIVE.put(THREAD, _Live(
        session=SimpleNamespace(terminate=AsyncMock()), parent_thread_id=None, name="cc",
        corsia_turn=TurnIdentity(batch.turn_id, batch.turn_order), turn_active=True,
    ))
    return batch.turn_id


async def _open_turn(harness: str, monkeypatch, row: dict) -> str:
    """One running Turn whose provider has its input."""
    if harness == "claude-code":
        return _claude_turn()
    if harness == "codex":
        from codex_runtime_fixtures import _active_live, _FenceSession
        from infra.database import get_db

        db = get_db()
        db.execute("DELETE FROM threads WHERE id=?", (THREAD,))
        db.commit()
        db.close()
        return _active_live(THREAD, _FenceSession(THREAD, request_idle=True), pending_tool=False).corsia_turn.turn_id
    from core import native_turn_runtime
    from infra.background_tasks import track_background_task
    from infra.turn_admission_driver import drive_turn_admission

    _native(monkeypatch, row)
    reached = asyncio.Event()

    async def during_the_response(*_args, on_provider_response, on_step, cancel_event, **_kwargs):
        await on_provider_response()
        reached.set()
        await cancel_event.wait()
        await on_step("turn_cancelled", {})

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", during_the_response)
    batch = _send("first", "stopped-turn", intent="apply_now")
    track_background_task(asyncio.create_task(drive_turn_admission(batch)))
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    return batch.turn_id


async def _stop_process() -> None:
    """Stop the runtimes in the order ``lifespan`` does, the loop already let go."""
    import infra.app_loop as app_loop
    from subagents import cc_shutdown, codex_runtime

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    await codex_runtime.shutdown_all()
    await cc_shutdown.shutdown_all()
    await _shut_down()


async def _start_again(monkeypatch, boot: str = "next-boot", *, told_to_stop: bool = False):
    """The whole durable startup pass, as a new process: one nothing has told to stop, unless asked."""
    import infra.app_loop as app_loop
    from automation.restart_startup import reconcile_startup_continuity

    app_loop.capture(asyncio.get_running_loop())
    if told_to_stop:
        app_loop.begin_shutdown()
    monkeypatch.setattr("core.turn_core.BOOT_EPOCH", boot)
    recovered, _wakes_for, _ = await reconcile_startup_continuity(logger)
    return recovered


@pytest.fixture(autouse=True)
def _no_runtime_left():
    from codex_runtime_fixtures import _reset_runtime
    from infra import shutdown_claims
    from subagents.cc_runtime_state import _LIVE

    yield
    shutdown_claims._CUT_OFF.clear()  # a real one ends with its process
    _LIVE.pop(THREAD, None)
    _reset_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", ["claude-code", "codex", "native"])
async def test_a_stop_ends_the_turn_and_its_queued_message_runs_once(
    thread, drained, monkeypatch, harness,  # noqa: F811
):
    """With no tool call for the signal to end, nothing resumes the Turn."""
    turn_id = await _open_turn(harness, monkeypatch, thread)
    _send("second", "unused")
    await _stop_process()

    assert _rows("SELECT id,status FROM active_turns") == [(turn_id, "cancelled")]
    assert _rows("SELECT delivery_state,active_turn_id FROM messages WHERE id='second'") == [("queued", None)]
    recovered = await _start_again(monkeypatch)
    assert [[item.message_id for item in batch.items] for batch in recovered.batches] == [["second"]]
    assert (recovered.settlements, _wakes()) == ((), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["once", "asked-to-resume", "is-a-recovery", "ambiguous-input"])
async def test_a_turn_whose_call_the_stop_ended_is_woken_at_most_once(
    thread, drained, monkeypatch, case,  # noqa: F811
):
    from automation import restart_wakes, self_restart
    from infra.shutdown_claims import cut_off

    turn_id = _claude_turn({"kind": "restart_recovery"} if case == "is-a-recovery" else None,
                           "ambiguous" if case == "ambiguous-input" else "accepted")
    if case == "asked-to-resume":
        operation = self_restart.try_acquire(None, None, None, None, "test restart")
        for before, after in (("holding", "steering"), ("steering", "draining")):
            assert self_restart.transition_operation(operation, expected=before, target=after)
        restart_wakes.register_restart_resume(THREAD, turn_id)
    cut_off(turn_id)
    await _stop_process()
    # Nothing may answer a message that may not have arrived, so that Turn ends here.
    left = case != "ambiguous-input"
    assert _rows("SELECT status FROM active_turns") == [("running" if left else "cancelled",)]

    for _ in range(2):  # the same boot again adds nothing
        await _start_again(monkeypatch)
        assert _rows(f"SELECT status FROM active_turns WHERE id='{turn_id}'") == [("error" if left else "cancelled",)]
        # A recovery Turn's one wake is the input that started it.
        assert _wakes() == (1 if left else 0)


@pytest.mark.asyncio
async def test_a_drained_restart_resumes_nothing_and_runs_the_held_message(
    thread, drained, monkeypatch,  # noqa: F811
):
    """With no Turn running at the stop, an update does what it did before."""
    from automation import self_restart

    operation = self_restart.try_acquire(None, None, None, None, "test restart")
    for before, after in (("holding", "steering"), ("steering", "draining"), ("draining", "ready")):
        assert self_restart.transition_operation(operation, expected=before, target=after)
    assert _send("held", "unused", intent="apply_now") is None
    await _stop_process()
    assert _rows("SELECT COUNT(*) FROM active_turns") == [(0,)]
    recovered = await _start_again(monkeypatch)
    assert [[item.message_id for item in batch.items] for batch in recovered.batches] == [["held"]]
    assert (recovered.settlements, _wakes()) == ((), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("told_to_stop", [False, True], ids=["crashed", "told-to-stop"])
async def test_a_startup_that_ends_early_keeps_the_message_for_the_next_one(
    thread, drained, monkeypatch, told_to_stop,  # noqa: F811
):
    """The signal can land before recovery runs. The message is then as safe as after a crash there."""
    dead = _send("first", "dead-turn", intent="apply_now").turn_id
    for boot in ("early-boot", "next-boot"):
        await _start_again(monkeypatch, boot, told_to_stop=told_to_stop and boot == "early-boot")
        ((owner, owner_boot),) = _rows("SELECT id,boot_epoch FROM active_turns WHERE status='running'")
        assert (owner != dead, owner_boot) == (True, boot)
        assert _rows("SELECT delivery_state,active_turn_id FROM messages WHERE id='first'") == [("queued", owner)]
        # The interrupted Turn is woken for once, however many startups follow.
        assert _rows(f"SELECT reason,status FROM restart_wake_registrations WHERE turn_id='{dead}'") == [
            ("restart_recovery", "woken")]
        assert _wakes() == (1 if boot == "early-boot" else 2)  # the early startup's own Turn is the second
