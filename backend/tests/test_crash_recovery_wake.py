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
async def test_recovery_turn_does_not_start_another_recovery(isolated_db):
    db = get_db()
    _dead(db, metadata={'kind': 'restart_recovery'})
    await restart_startup.reconcile_startup_continuity(logger)
    assert len(_notices(db)) == 1  # the input that started the dead Turn
    assert db.execute("SELECT COUNT(*) FROM restart_wake_registrations WHERE turn_id='dead-turn'").fetchone()[0] == 0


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
