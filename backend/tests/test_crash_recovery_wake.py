"""A crash gives each dead Turn at most one existing restart recovery wake."""
from __future__ import annotations

import json

import pytest
from loguru import logger

from automation import restart_startup, restart_wakes
from infra.database import get_db


def _dead(db, *, metadata=None, archived=False):
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at,lifecycle_state,archived_reason) "
        "VALUES ('crash-thread','test-user','native/test','t','t',?,?)",
        ('archived' if archived else 'active', 'user' if archived else None),
    )
    db.execute(
        "INSERT INTO active_turns (id,thread_id,status,started_at,boot_epoch,execution_epoch,model) "
        "VALUES ('dead-turn','crash-thread','running','t','old-boot',0,'native/test')"
    )
    if metadata:
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,active_turn_id,metadata,delivery_state) "
            "VALUES ('recovery-input','crash-thread','system','input','t','dead-turn',?,'delivered')",
            (json.dumps(metadata),),
        )
    db.commit()


def _notices(db):
    return db.execute(
        "SELECT content,metadata FROM messages WHERE json_valid(metadata) "
        "AND json_extract(metadata,'$.kind')='restart_recovery' ORDER BY id"
    ).fetchall()


@pytest.mark.asyncio
async def test_dead_turn_materializes_once_same_boot(isolated_db):
    db = get_db()
    _dead(db)
    recovered, wakes, _ = await restart_startup.reconcile_startup_continuity(logger)
    assert recovered.ended_turns == (("crash-thread", "dead-turn"),)
    assert "crash-thread" in wakes
    notices = _notices(db)
    assert len(notices) == 1
    assert restart_wakes._EVENTS['restart_recovery'][2] in notices[0]['content']
    await restart_startup.reconcile_startup_continuity(logger)
    assert len(_notices(db)) == 1


@pytest.mark.asyncio
async def test_unsettled_provider_write_is_quarantined_without_recovery(isolated_db):
    db = get_db()
    _dead(db)
    db.execute(
        "INSERT INTO messages (id,thread_id,role,content,created_at,delivery_state,input_order,"
        "delivery_intent,active_turn_id,delivery_attempt_id,write_started_at,write_outcome) "
        "VALUES ('input','crash-thread','user','input','t','queued',1,"
        "'apply_now','dead-turn','attempt','t',NULL)"
    )
    db.commit()
    await restart_startup.reconcile_startup_continuity(logger)
    assert db.execute("SELECT write_outcome FROM messages WHERE id='input'").fetchone()[0] == 'ambiguous'
    assert db.execute("SELECT COUNT(*) FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 0
    assert _notices(db) == []


@pytest.mark.asyncio
async def test_recovery_turn_does_not_start_another_recovery(isolated_db):
    db = get_db()
    _dead(db, metadata={'kind': 'restart_recovery'})
    await restart_startup.reconcile_startup_continuity(logger)
    assert len(_notices(db)) == 1  # the input that started the dead Turn
    assert db.execute("SELECT COUNT(*) FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_recovery_claimed_at_safe_boundary_also_suppresses_recovery(isolated_db):
    from events.delivery import enqueue_event_wake
    from infra.thread_driver import admit_input
    from infra.thread_inputs import claim_safe_boundary

    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,model,created_at,updated_at) "
               "VALUES ('crash-thread','test-user','native/test','t','t')")
    db.commit()
    admission = admit_input('crash-thread', role='user', content='start', intent='apply_now',
                            message_id='initial', turn_id='dead-turn', boot_epoch='old-boot',
                            admitted_at='t', db=db)
    assert admission.batch is not None
    enqueue_event_wake('crash-thread', 'system.restart.recovery', 'recover',
                       metadata={'kind': 'restart_recovery'}, message_id='later', db=db)
    claimed = claim_safe_boundary('crash-thread', 'dead-turn', db=db)
    assert claimed is not None and [item.message_id for item in claimed.items] == ['later']
    await restart_startup.reconcile_startup_continuity(logger)
    assert db.execute("SELECT COUNT(*) FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 0
    assert len(_notices(db)) == 1


@pytest.mark.asyncio
async def test_new_wake_is_driven_after_settlement_without_successor(isolated_db, monkeypatch):
    from unittest.mock import AsyncMock

    db = get_db()
    _dead(db)
    recovered, wakes, _ = await restart_startup.reconcile_startup_continuity(logger)
    assert recovered.settlements[0].successor is None
    drive = AsyncMock()
    monkeypatch.setattr('infra.thread_execution.drive_thread', drive)
    monkeypatch.setattr(restart_startup, '_drive_recovered_settlement', AsyncMock())
    monkeypatch.setattr(restart_startup, '_replay_held_webhooks', AsyncMock())
    monkeypatch.setattr('infra.carry_in_drain.request_drain', lambda: None)
    await restart_startup.drive_startup_continuity(recovered, wakes, logger)
    drive.assert_awaited_once_with('crash-thread')


@pytest.mark.asyncio
async def test_settlement_with_post_recovery_notice_drives_once(isolated_db, monkeypatch):
    from unittest.mock import AsyncMock

    db = get_db()
    _dead(db)
    recovered, wakes, _ = await restart_startup.reconcile_startup_continuity(logger)
    assert recovered.recovered_wake_threads == ('crash-thread',)
    drive = AsyncMock()
    settlement = AsyncMock()
    monkeypatch.setattr('infra.thread_execution.drive_thread', drive)
    monkeypatch.setattr(restart_startup, '_drive_recovered_settlement', settlement)
    monkeypatch.setattr(restart_startup, '_replay_held_webhooks', AsyncMock())
    monkeypatch.setattr('infra.carry_in_drain.request_drain', lambda: None)
    await restart_startup.drive_startup_continuity(recovered, wakes, logger)
    settlement.assert_awaited_once()
    drive.assert_awaited_once_with('crash-thread')


@pytest.mark.asyncio
async def test_existing_hard_cap_registration_is_not_doubled(isolated_db):
    db = get_db()
    _dead(db)
    restart_wakes.register_hard_recovery('crash-thread', 'dead-turn', db=db)
    # An operation-scoped registration has a different deterministic ID from
    # the external registration boot would otherwise create.
    db.execute("UPDATE restart_wake_registrations SET id='operation-registration', operation_id='old-operation'")
    db.commit()
    await restart_startup.reconcile_startup_continuity(logger)
    assert len(_notices(db)) == 1
    assert db.execute("SELECT COUNT(*) FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_unavailable_thread_registration_is_unresolved(isolated_db):
    db = get_db()
    _dead(db, archived=True)
    await restart_startup.reconcile_startup_continuity(logger)
    assert db.execute("SELECT status FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 'unresolved'
    assert _notices(db) == []
