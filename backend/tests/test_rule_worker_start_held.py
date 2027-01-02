"""A rule's worker start that meets a stop or a restart hold runs later and says so (#4677).

The worker's first task waits in the queue, as any input that arrives then does. The start stays
open, its process ends, and the next startup (or the restart's release) runs the task. Everything
is real but the ``claude`` process, which is the fake one of ``rule_worker_helpers``.
"""

from __future__ import annotations

import asyncio
import threading
import uuid

import pytest

from infra.background_tasks import drain
from test_feed_account_check_off_event_loop import HANG_GUARD, _until
from tests.background_tasks_helpers import drained  # noqa: F401
from tests.rule_worker_helpers import (  # noqa: F401
    WORKFLOW, make_rule, owner_wakes, request, settle_all, starts, world, worker_events,
)
from tests.test_shutdown_holds_prepared_turn import _begin_stop


def _first_task(worker: str) -> list[tuple]:
    from infra.database import get_db

    return [tuple(row) for row in get_db().execute(
        "SELECT delivery_state, active_turn_id FROM messages WHERE thread_id=? AND role='user'",
        (worker,)).fetchall()]


async def _start_while_held(monkeypatch, rule: str) -> str:
    """One worker pass while new work is held: the start is open, its task queued, no process left."""
    from automation import worker_runner
    from subagents.cc_runtime_state import _LIVE

    monkeypatch.setattr(worker_runner, "poke", lambda **_kwargs: None)
    assert await worker_runner.drive() == 1
    outcome, reason, _identity, worker = starts(rule)[0]
    assert (outcome, reason) == ("started", None)
    assert _first_task(worker) == [("queued", None)]
    assert _LIVE.get(worker) is None
    assert worker_events() == [] and owner_wakes() == []
    return worker


@pytest.mark.asyncio
async def test_a_start_during_a_shutdown_stays_open_and_returns_after_the_restart(
    world, drained, monkeypatch,  # noqa: F811
):
    import infra.app_loop as app_loop
    from infra.thread_execution import drive_claimed_batch
    from infra.thread_recovery import recover_threads

    rule = await make_rule()
    await request()
    await _begin_stop()
    worker = await _start_while_held(monkeypatch, rule)
    await drain()

    app_loop.capture(asyncio.get_running_loop())
    recovered = recover_threads(
        boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: str(uuid.uuid4()),
    )
    (batch,) = [batch for batch in recovered.batches if batch.thread_id == worker]
    await drive_claimed_batch(batch)
    await settle_all()
    assert starts(rule)[0][:2] == ("returned", None)
    assert [kind for kind, _ in worker_events()] == ["worker.result"]
    assert owner_wakes() == []


@pytest.mark.asyncio
async def test_a_start_during_a_restart_hold_returns_once_the_restart_is_called_off(
    world, monkeypatch,  # noqa: F811
):
    from automation import self_restart
    from automation.restart_settlement import abort_restart_control
    from infra.database import get_db

    rule = await make_rule()
    await request()
    db = get_db()
    operation = self_restart.try_acquire(None, None, None, None, "test update", db=db)
    assert operation is not None
    assert self_restart.transition_operation(operation, expected="holding", target="steering", db=db)
    db.commit()
    await _start_while_held(monkeypatch, rule)

    assert await abort_restart_control(operation, cancelled=True)
    await settle_all()
    assert starts(rule)[0][:2] == ("returned", None)
    assert [kind for kind, _ in worker_events()] == ["worker.result"]
    assert owner_wakes() == []


def _force_order(monkeypatch, first: str) -> None:
    """Keep the worker's start at its bind until the time-limit Stop marks its Turn, then order their two saves."""
    from core import stop_causes
    from infra import failed_child_admission
    from subagents import cc_accept
    from ws import stop_control

    start_saved, stop_saved = threading.Event(), threading.Event()
    bind, settle = cc_accept.bind_preadmitted_turn, failed_child_admission.settle_failed_batch
    commit = stop_control._commit_stop_terminal

    async def held_bind(thread_id, identity, *runtime):
        await _until(lambda: stop_causes.being_stopped(identity.turn_id))
        await bind(thread_id, identity, *runtime)

    async def held_settle(*args, **kwargs):
        if first == "the Stop":
            await _until(stop_saved.is_set)
        result = await settle(*args, **kwargs)
        start_saved.set()
        return result

    def held_commit(*args, **kwargs):
        assert first == "the Stop" or start_saved.wait(HANG_GUARD)
        result = commit(*args, **kwargs)
        stop_saved.set()
        return result

    monkeypatch.setattr(cc_accept, "bind_preadmitted_turn", held_bind)
    monkeypatch.setattr(failed_child_admission, "settle_failed_batch", held_settle)
    monkeypatch.setattr(stop_control, "_commit_stop_terminal", held_commit)


@pytest.mark.asyncio
@pytest.mark.parametrize("saves_first", [None, "the start", "the Stop"])
async def test_time_spent_held_uses_none_of_the_workers_time_limit(world, monkeypatch, saves_first):  # noqa: F811
    """Held 40 minutes with a 30-minute limit: it is stopped 30 minutes into its Turn, not at once.

    The Stop can meet the worker while its process is still starting. Whichever side then saves the
    Turn's end, this pass settles the start as past its limit.
    """
    from datetime import datetime, timedelta

    from automation import self_restart, worker_runner, worker_settings
    from automation.restart_settlement import abort_restart_control
    from infra.database import get_db, write_transaction
    from infra.time import utc_now

    def at(minutes: int) -> None:
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(minutes=minutes)

        monkeypatch.setattr(worker_settings, "datetime", Later)

    world["reply"].write_text("HANG")
    sidecar = world["root"] / "skills" / WORKFLOW / "corsia.yaml"
    sidecar.write_text(sidecar.read_text() + "  worker:\n    time_limit_minutes: 30\n")
    rule = await make_rule()
    await request()
    db = get_db()
    operation = self_restart.try_acquire(None, None, None, None, "test update", db=db)
    assert self_restart.transition_operation(operation, expected="holding", target="steering", db=db)
    db.commit()
    worker = await _start_while_held(monkeypatch, rule)
    if saves_first is not None:
        _force_order(monkeypatch, saves_first)
    at(40)
    await worker_runner.drive()
    assert starts(rule)[0][:2] == ("started", None)

    assert await abort_restart_control(operation, cancelled=True)
    for _ in range(300):
        if get_db().execute("SELECT 1 FROM active_turns WHERE thread_id=? AND status='running'",
                            (worker,)).fetchone():
            break
        await asyncio.sleep(0.02)
    with write_transaction(None, scope="rule_worker_held_limit") as tx:
        began = (utc_now() + timedelta(minutes=40)).isoformat()
        assert tx.execute("UPDATE active_turns SET started_at=? WHERE thread_id=?", (began, worker)).rowcount == 1
    at(45)
    await worker_runner.drive()
    assert starts(rule)[0][:2] == ("started", None)
    at(71)
    await worker_runner.drive()
    assert starts(rule)[0][:2] == ("no_result", "the agent ran past its 30-minute limit")
