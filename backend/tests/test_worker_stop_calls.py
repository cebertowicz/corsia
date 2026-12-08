"""Worker stops are sent only after the enclosing write succeeds."""

import sqlite3

import pytest

from core import thread_lifecycle, worker_run_lifecycle
from infra.database import TransactionOwnershipError, write_transaction
from infra.schema import SCHEMA_SQL


def test_stop_after_write_and_not_rollback(monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('owner','u','t','t')")
    db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
               "VALUES ('turn','owner',0,'model','running','t','boot')")
    sent = []
    monkeypatch.setattr(worker_run_lifecycle, "_submit_worker_stops", lambda stops: sent.extend(stops))
    with pytest.raises(TransactionOwnershipError):
        thread_lifecycle.stop_worker_turn(db, "owner", reason="done")
    with pytest.raises(RuntimeError):
        with write_transaction(db, scope="test") as conn:
            assert thread_lifecycle.stop_worker_turn(conn, "owner", reason="done")
            assert not sent
            raise RuntimeError("rollback")
    assert not sent
    with write_transaction(db, scope="test") as conn:
        assert thread_lifecycle.stop_worker_turn(conn, "owner", reason="done")
        assert not sent
    assert sent == [("owner", "turn")]
    db.close()


@pytest.mark.asyncio
async def test_stop_submits_to_app_loop(monkeypatch):
    from infra import app_loop
    from ws import stop_control

    queued = []
    calls = []
    monkeypatch.setattr(app_loop, "submit", queued.append)
    async def stop(sid, turn_id, *, plan_limit):
        calls.append((sid, turn_id, plan_limit))
    monkeypatch.setattr(stop_control, "stop_turn_for_cause", stop)
    worker_run_lifecycle._submit_worker_stops([("worker", "turn")])
    await queued[0]
    assert calls == [("worker", "turn", False)]


def test_end_worker_archives_spawned_worker(monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('parent','u','t','t')")
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at,spawned_by) "
               "VALUES ('worker','u','t','t','parent')")
    with write_transaction(db, scope="test") as conn:
        assert thread_lifecycle.end_worker(conn, "worker", reason="done")
    row = db.execute("SELECT lifecycle_state, archived_reason FROM threads WHERE id='worker'").fetchone()
    assert tuple(row) == ("archived", "run_closed")
    db.close()


def test_end_worker_refuses_roster(monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('parent','u','t','t')")
    db.execute("INSERT INTO threads (id,user_id,created_at,updated_at,spawned_by,agent_enabled) "
               "VALUES ('worker','u','t','t','parent',1)")
    with write_transaction(db, scope="test") as conn:
        assert not thread_lifecycle.end_worker(conn, "worker", reason="done")
    assert db.execute("SELECT lifecycle_state FROM threads WHERE id='worker'").fetchone()[0] == "active"
    db.close()
