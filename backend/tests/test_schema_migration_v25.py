"""Schema v25 frees queued inputs whose promised release never came.

Two stranded shapes are covered, each followed by the one startup recovery
pass that runs after every migration, because freeing a row only matters if
the thread then answers it without anyone touching it (invariant 3.8).
"""

from __future__ import annotations


import pytest
from tests.v041_database import fresh_database

HELD_THREAD = "held-thread"


def _thread(db, thread_id, model, *, epoch=0, switch=None):
    pending_model, pending_epoch, status = switch or (None, None, None)
    db.execute(
        "INSERT INTO threads "
        "(id,user_id,model,execution_epoch,pending_model,pending_execution_epoch,"
        "switch_status,switch_operation_id,switch_after_input_order,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,'t0','t0')",
        (
            thread_id, "user-1", model, epoch, pending_model, pending_epoch, status,
            f"switch-{thread_id}" if status else None, 0 if status else None,
        ),
    )


def _input(db, message_id, thread_id, order, model, epoch, **fields):
    columns = {
        "id": message_id, "thread_id": thread_id, "role": "user",
        "content": message_id, "created_at": f"t{order}", "delivery_state": "queued",
        "input_order": order, "target_execution_epoch": epoch, "target_model": model,
        **fields,
    }
    names = ",".join(columns)
    marks = ",".join("?" for _ in columns)
    db.execute(f"INSERT INTO messages ({names}) VALUES ({marks})", tuple(columns.values()))


def _hold(**extra):
    return {
        "write_outcome": "proved_no_write", "delivery_attempt_id": "old-attempt",
        "delivery_error": "minimum meaningful cold fork input does not fit",
        **extra,
    }


def _recover(db):
    from infra.thread_recovery import recover_threads

    return recover_threads(
        boot_epoch="new-boot", recovered_at="t9",
        successor_id=lambda thread_id: f"recovered-{thread_id}", db=db,
    )


def _claimed(recovery, thread_id):
    return [
        [item.message_id for item in batch.items]
        for batch in recovery.batches if batch.thread_id == thread_id
    ]


def _row(db, message_id):
    return dict(db.execute(
        "SELECT target_model,target_execution_epoch,write_outcome,delivery_attempt_id,"
        "delivery_error,delivery_revision FROM messages WHERE id=?", (message_id,),
    ).fetchone())


@pytest.fixture
def held_inputs():
    db = fresh_database()
    db.execute("PRAGMA foreign_keys=ON")
    for model in ("local/held", "local/other"):
        db.execute(
            "INSERT INTO models (id,provider,provider_model_id,litellm_model,"
            "display_name,context_window,created_at,updated_at) "
            "VALUES (?,'local',?,?,?,100000,'t0','t0')",
            (model, model, model, model),
        )
    try:
        yield db
    finally:
        db.close()


def _release(db):
    from infra.input_writes import release_checkpoint_inputs

    db.execute("BEGIN IMMEDIATE")
    released = release_checkpoint_inputs(db, "local/held", thread_id=HELD_THREAD)
    db.commit()
    return released


def test_a_released_passive_digest_rides_with_the_next_real_input(held_inputs):
    """Passive context never starts a Turn, but once released it stops blocking."""
    import json

    from infra.thread_inputs import start_idle_turn

    db = held_inputs
    _thread(db, HELD_THREAD, "local/held")
    _input(
        db, "held-digest", HELD_THREAD, 1, "local/held", 0, role="system",
        metadata=json.dumps({"type": "context_event", "event_disposition": "passive"}),
        **_hold(),
    )
    db.commit()

    _release(db)

    assert _claimed(_recover(db), HELD_THREAD) == []
    _input(db, "real-ask", HELD_THREAD, 2, "local/held", 0)
    db.commit()
    batch = start_idle_turn(
        HELD_THREAD, turn_id="next-turn", boot_epoch="new-boot", started_at="t10", db=db,
    )
    assert [item.message_id for item in batch.items] == ["held-digest", "real-ask"]


def test_a_release_leaves_a_stale_other_model_or_in_flight_hold(held_inputs):
    db = held_inputs
    _thread(db, HELD_THREAD, "local/held", epoch=1)
    _input(db, "stale-epoch", HELD_THREAD, 1, "local/held", 0, **_hold())
    _input(db, "other-model", HELD_THREAD, 2, "local/other", 1, **_hold())
    _input(db, "in-flight", HELD_THREAD, 3, "local/held", 1,
           **_hold(write_started_at="t3"))
    db.commit()
    before = {mid: _row(db, mid) for mid in ("stale-epoch", "other-model", "in-flight")}

    _release(db)

    assert {mid: _row(db, mid) for mid in before} == before
