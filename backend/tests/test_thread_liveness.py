"""The queued count an agent reads when it checks on another thread."""

from __future__ import annotations

import pytest

from infra.passive_changes import append_change, materialize_pending_digest
from infra.input_admission import accept_thread_input
from infra.thread_inputs import start_idle_turn
from infra.thread_liveness import read_thread_liveness


@pytest.fixture
def digest_waiting(main_db, monkeypatch):
    """An idle thread with one passive digest queued, written the way CORSIA writes it."""
    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    main_db.execute(
        "INSERT INTO artifact_identities "
        "(id,integration,type,external_id,state,retention,created_at,updated_at) "
        "VALUES ('artifact','github','pr','artifact','active','durable','t0','t0')")
    main_db.execute(
        "INSERT INTO artifact_registrations "
        "(id,artifact_id,parent_thread_id,relationship_state,created_at,updated_at) "
        "VALUES ('registration','artifact','main-1','subscriber-recent','t0','t0')")
    append_change(main_db, object_kind="artifact", object_id="artifact", change_kind="updated",
                  summary="new state", created_at="t1")
    assert materialize_pending_digest(main_db, "main-1") is not None
    main_db.commit()
    return main_db


def _queued(db) -> int:
    return read_thread_liveness("main-1", turn_active=False, db=db).queued_inputs


def _start(db):
    return start_idle_turn("main-1", turn_id="turn-1", boot_epoch="test", started_at="t1", db=db)


def test_passive_context_that_starts_no_turn_is_not_counted_as_queued(digest_waiting):
    db = digest_waiting
    assert db.execute("SELECT COUNT(*) FROM messages WHERE delivery_state='queued'").fetchone()[0] == 1
    assert _start(db) is None
    assert _queued(db) == 0


def test_an_input_that_starts_a_turn_is_counted_beside_waiting_context(digest_waiting):
    db = digest_waiting
    accept_thread_input("main-1", role="user", content="more", intent="apply_now", message_id="ask", db=db)
    accept_thread_input(
        "main-1", role="system", content="wake", intent="apply_now", message_id="wake", db=db,
        metadata={"type": "context_event", "event_disposition": "wake"})
    db.commit()
    assert _queued(db) == 2
    assert _start(db) is not None
