"""A restart hold stops every path that would start or extend a Turn with new work."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from automation import self_restart


def _running_turn_with_hold(db) -> tuple[str, str]:
    """A running Turn on a thread whose restart operation has entered steering."""
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_driver import admit_input

    thread_id, turn_id = "held-claims-thread", "held-claims-turn"
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
        "VALUES (?,?,?,?,?)",
        (thread_id, "user-1", "oMLX/qwen", "t0", "t0"),
    )
    db.commit()
    admission = admit_input(
        thread_id, role="user", content="running work", intent="apply_now",
        message_id="running-input", turn_id=turn_id, boot_epoch="boot-1",
        admitted_at="t1", db=db,
    )
    assert admission.batch is not None
    begin_batch_write(admission.batch, attempt_id="running-write", started_at="t1", db=db)
    settle_batch_write("running-write", outcome="accepted", db=db)
    db.commit()
    operation_id = self_restart.try_acquire(None, None, None, None, "test update", db=db)
    assert operation_id is not None
    assert self_restart.transition_operation(
        operation_id, expected="holding", target="steering", db=db,
    )
    db.commit()
    assert self_restart.restart_holds_new_work(db=db) is True
    return thread_id, turn_id


def _queue_input_during_hold(db, thread_id: str) -> None:
    from infra.thread_driver import admit_input

    admission = admit_input(
        thread_id, role="user", content="sent during the update", intent="apply_now",
        message_id="held-input", turn_id="must-not-start", boot_epoch="boot-1",
        admitted_at="t2", db=db,
    )
    assert admission.held_for_restart is True
    assert admission.batch is None


def _queued_state(db) -> tuple:
    row = db.execute(
        "SELECT delivery_state,active_turn_id FROM messages WHERE id='held-input'"
    ).fetchone()
    return tuple(row)


def test_turn_end_during_hold_starts_no_successor_for_a_queued_input(isolated_db) -> None:
    """A Turn that ends mid-drain leaves the held input queued instead of starting its successor."""
    from core.turn_core import BOOT_EPOCH
    from infra.database import get_db
    from infra.thread_driver import finish_turn

    db = get_db()
    try:
        thread_id, turn_id = _running_turn_with_hold(db)
        _queue_input_during_hold(db, thread_id)
        finish_turn(
            turn_id, outcome="completed", ended_at="t3",
            successor_turn_id="must-not-start-successor", boot_epoch=BOOT_EPOCH, db=db,
        )
        assert _queued_state(db) == ("queued", None)
        assert db.execute(
            "SELECT COUNT(*) FROM active_turns WHERE id='must-not-start-successor'"
        ).fetchone()[0] == 0
        # The held input runs right after the update: no idle fold is armed for this thread.
        assert db.execute(
            "SELECT idle_checkpoint_pending FROM active_turns WHERE id=?", (turn_id,),
        ).fetchone()[0] == 0
    finally:
        db.close()


def test_safe_boundary_during_hold_claims_no_new_input_into_the_running_turn(isolated_db) -> None:
    """A running Turn reaching a safe boundary mid-drain does not absorb input sent after the cutoff."""
    from infra.database import get_db
    from infra.thread_inputs import claim_safe_boundary

    db = get_db()
    try:
        thread_id, turn_id = _running_turn_with_hold(db)
        _queue_input_during_hold(db, thread_id)
        assert claim_safe_boundary(thread_id, turn_id, db=db) is None
        assert _queued_state(db) == ("queued", None)
    finally:
        db.close()


def test_abort_wakes_an_idle_thread_whose_input_waited_out_the_hold(isolated_db) -> None:
    """Aborting the restart resumes a thread whose Turn ended mid-drain with input still queued."""
    from core.turn_core import BOOT_EPOCH
    from automation.restart import _release_restart_control
    from infra.database import get_db
    from infra.thread_driver import finish_turn

    db = get_db()
    try:
        thread_id, turn_id = _running_turn_with_hold(db)
        _queue_input_during_hold(db, thread_id)
        finish_turn(
            turn_id, outcome="completed", ended_at="t3",
            successor_turn_id="must-not-start-successor", boot_epoch=BOOT_EPOCH, db=db,
        )
        db.commit()
        operation_id = self_restart.in_flight_request()["id"]
    finally:
        db.close()

    woken = _release_restart_control(
        str(operation_id), "restart cancelled", True, None, None,
    )

    assert woken == (thread_id,)


@pytest.fixture
def launched(monkeypatch):
    """Claims are real; only the call to the model is replaced."""
    drive = AsyncMock(return_value=SimpleNamespace(started=True))
    # Importing thread_execution copies the driver's function, so patch it before the driver:
    # a first import after that would keep the mock for every later test.
    monkeypatch.setattr("infra.thread_execution.drive_turn_admission", drive)
    monkeypatch.setattr("infra.turn_admission_driver.drive_turn_admission", drive)
    return drive


def _limited_idle_thread(db, thread_id: str) -> None:
    """An idle thread with one queued input, held by a usage limit that has just reset."""
    from connections.harness_usage import record_limited
    from infra.input_admission import accept_thread_input
    from vendor_account_fixtures import default_receipt

    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
        "VALUES (?,'user-1','claude-code/sonnet','t0','t0')",
        (thread_id,),
    )
    db.commit()
    accept_thread_input(
        thread_id, role="user", content="work", intent="apply_now",
        message_id="held-input", created_at="2026-01-01T00:00:00+00:00", db=db,
    )
    record_limited(
        provider="claude-code", reason="weekly", scope_model="sonnet", source="test", db=db,
        resets_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        receipt=default_receipt("claude-code", db=db),
    )
    db.commit()


async def _idle_start() -> None:
    from infra.thread_execution import drive_idle_thread

    await drive_idle_thread("idle-thread")


async def _limit_release() -> None:
    from infra.connection_limit_drive import drive_limit_releases

    await drive_limit_releases(datetime.now(timezone.utc))


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_idle_start, _limit_release])
async def test_an_idle_start_waits_out_the_hold_and_runs_after_it(
    isolated_db, signed_in_defaults, launched, start,
) -> None:
    """Neither an idle start nor a reset limit's probe claims mid-drain, and neither is used up by it."""
    from automation.restart import _release_restart_control
    from infra.database import get_db

    db = get_db()
    try:
        _limited_idle_thread(db, "idle-thread")
        operation_id = self_restart.try_acquire(None, None, None, None, "test update", db=db)
        assert operation_id is not None
        assert self_restart.transition_operation(
            operation_id, expected="holding", target="steering", db=db,
        )
        db.commit()

        await start()

        assert _queued_state(db) == ("queued", None)
        launched.assert_not_awaited()
        woken = _release_restart_control(operation_id, "restart cancelled", True, None, None)
        assert woken == ("idle-thread",)

        await start()

        running = db.execute("SELECT thread_id FROM active_turns WHERE status='running'").fetchall()
        assert [row["thread_id"] for row in running] == ["idle-thread"]
        launched.assert_awaited_once()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_usage_limit_probe_claims_nothing_once_the_stop_has_begun(
    isolated_db, signed_in_defaults, launched, monkeypatch,
) -> None:
    from infra.database import get_db

    db = get_db()
    try:
        _limited_idle_thread(db, "idle-thread")
        monkeypatch.setattr("infra.app_loop._ENDING", asyncio.get_running_loop())
        await _limit_release()
        assert _queued_state(db) == ("queued", None)
    finally:
        db.close()


@pytest.mark.asyncio
async def test_an_idle_start_refused_while_startup_resumes_runs_after_the_release(
    isolated_db, launched, monkeypatch,
) -> None:
    """Recovery has already passed the thread over, so only the release can say that its input waits."""
    from automation import restart_startup
    from infra.database import get_db
    from infra.input_admission import accept_thread_input
    from infra.shutdown_claims import claim_idle_turn
    from loguru import logger

    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
            "VALUES ('idle-thread','user-1','oMLX/qwen','t0','t0')",
        )
        db.commit()
        operation_id = self_restart.try_acquire(None, None, None, None, "test update", db=db)
        assert operation_id is not None
        assert self_restart.transition_operation(
            operation_id, expected="holding", target="steering", db=db,
        )
        db.commit()
        refused = object()

        def input_lands_after_recovery() -> list[str]:
            accept_thread_input(
                "idle-thread", role="user", content="work", intent="apply_now",
                message_id="held-input", created_at="2026-01-01T00:00:00+00:00", db=db,
            )
            db.commit()
            assert claim_idle_turn(
                "idle-thread", turn_id="must-not-start", boot_epoch="boot", started_at="t1", held=refused,
            ) is refused
            return []

        monkeypatch.setattr("doceditor.agent_comment_writes.recover_line", input_lands_after_recovery)
        monkeypatch.setattr(restart_startup, "_replay_held_webhooks", AsyncMock())

        recovered, wakes, _rolled_back = await restart_startup.reconcile_startup_continuity(logger)
        assert recovered.batches == () and wakes == ("idle-thread",)
        await restart_startup.drive_startup_continuity(recovered, wakes, logger)

        running = db.execute("SELECT thread_id FROM active_turns WHERE status='running'").fetchall()
        assert [row["thread_id"] for row in running] == ["idle-thread"]
        launched.assert_awaited_once()
    finally:
        db.close()


def _limited_agents(db) -> list[str]:
    """Agents waiting on one just-reset limit: two idle, and one whose Turn the old process never ended."""
    from connections.harness_usage import record_limited
    from infra.input_admission import accept_thread_input
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_inputs import start_idle_turn
    from vendor_account_fixtures import default_receipt

    def queue(thread_id: str, message_id: str) -> None:
        accept_thread_input(
            thread_id, role="user", content="work", intent="apply_now",
            message_id=message_id, created_at="2026-01-01T00:00:00+00:00", db=db,
        )

    agents = ["idle-1", "idle-2", "was-running"]
    for thread_id in agents:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
            "VALUES (?,'user-1','claude-code/sonnet','t0','t0')", (thread_id,),
        )
    db.commit()
    queue("was-running", "first")
    batch = start_idle_turn(
        "was-running", turn_id="old-turn", boot_epoch="old-boot", started_at="2026-01-01T00:00:00+00:00", db=db,
    )
    begin_batch_write(batch, attempt_id="old-write", started_at="2026-01-01T00:00:01+00:00", db=db)
    settle_batch_write("old-write", outcome="accepted", db=db)
    for thread_id in agents:
        queue(thread_id, f"waiting-{thread_id}")
    record_limited(
        provider="claude-code", reason="weekly", scope_model="sonnet", source="test", db=db,
        resets_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        receipt=default_receipt("claude-code", db=db),
    )
    db.commit()
    return agents


@pytest.mark.asyncio
@pytest.mark.parametrize("limit_lifts", [True, False])
async def test_agents_recovery_held_for_a_limit_are_asked_again_at_the_release(
    isolated_db, signed_in_defaults, launched, monkeypatch, limit_lifts,
) -> None:
    """A limit that lifts before the release starts them all; one only past its reset starts its one probe."""
    from automation import restart_startup
    from connections.harness_usage import record_allowed
    from infra.database import get_db
    from infra.shutdown_claims import claim_idle_turn
    from infra.thread_input_types import HeldAdmission
    from loguru import logger
    from vendor_account_fixtures import default_receipt

    db = get_db()

    def running() -> list[str]:
        rows = db.execute("SELECT thread_id FROM active_turns WHERE status='running' ORDER BY thread_id")
        return [row["thread_id"] for row in rows]

    try:
        agents = _limited_agents(db)
        operation_id = self_restart.try_acquire(None, None, None, None, "test update", db=db)
        assert operation_id is not None
        assert self_restart.transition_operation(
            operation_id, expected="holding", target="steering", db=db,
        )
        db.commit()
        receipt = default_receipt("claude-code", db=db)
        refused = object()  # the starts this verdict would trigger, as the hold answers them

        def verdict_lands_after_recovery() -> list[str]:
            assert running() == []  # recovery held every one of them
            if limit_lifts:
                record_allowed(
                    provider="claude-code", scope_model="sonnet", source="test",
                    receipt=receipt, release_signal=False,
                )
                for thread_id in agents:
                    assert claim_idle_turn(
                        thread_id, turn_id="must-not-start", boot_epoch="boot", started_at="t1", held=refused,
                    ) is refused
            return []

        monkeypatch.setattr("doceditor.agent_comment_writes.recover_line", verdict_lands_after_recovery)
        monkeypatch.setattr(restart_startup, "_replay_held_webhooks", AsyncMock())

        recovered, wakes, _rolled_back = await restart_startup.reconcile_startup_continuity(logger)
        assert sorted(item.thread_id for item in recovered.batches) == agents
        assert all(isinstance(item, HeldAdmission) != limit_lifts for item in recovered.batches)

        await _limit_release()  # the sweep starts before the drive, which waits for the model programs
        await restart_startup.drive_startup_continuity(recovered, wakes, logger)

        assert len(running()) == (len(agents) if limit_lifts else 1)
    finally:
        db.close()
