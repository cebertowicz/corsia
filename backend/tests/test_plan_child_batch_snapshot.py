"""Child summary reads remain inside the mutation's SQLite snapshot."""
from __future__ import annotations

import sqlite3
import threading
import time

from infra import write_admission
from plans import boundary, child_state_batch, mutations, open_tree_many, projections, service
from tests import test_plan_reconcile_release as helpers
from tests.test_plan_reconcile_release import db  # noqa: F401 - shared fixture


def _connection(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db


def test_child_state_batch_matches_individual_reads_without_per_plan_queries(db, monkeypatch):
    plans = []
    for index in range(12):
        thread_id = f"batch-child-{index}"
        db.execute(
            "INSERT INTO threads (id,user_id,spawned_by,model,created_at,updated_at) "
            "VALUES (?,'user','owner','test/model','t','t')", (thread_id,),
        )
        plan = service.ensure_plan("thread", thread_id, db=db)
        first = service.add_node(plan.id, kind="task", title="Open", acceptance_criteria="Done", db=db)
        second = service.add_node(plan.id, kind="task", title="Closed", acceptance_criteria="Done", db=db)
        service.transition_node(second.id, "closed", db=db)
        if index % 2:
            service.transition_node(first.id, "active", db=db)
        plans.append(service._plan_row(db, plan.id))
    db.commit()
    expected = {row["id"]: projections.plan_state(row["id"], db=db) for row in plans}

    def batch(rows):
        statements = []
        memo = {}
        db.set_trace_callback(statements.append)
        try:
            child_state_batch.prefetch_plan_states(db, rows, memo)
        finally:
            db.set_trace_callback(None)
        return memo, statements

    small, small_sql = batch(plans[:2])
    actual, all_sql = batch(plans)
    assert small == {row["id"]: expected[row["id"]] for row in plans[:2]}
    assert actual == expected
    assert len(all_sql) <= len(small_sql) + 4
    monkeypatch.setattr(child_state_batch.hierarchy, "_ID_CHUNK", 2)
    chunked, _ = batch(plans)
    assert chunked == expected


def test_child_state_batch_preserves_nested_delegation(db):
    db.execute(
        "INSERT INTO threads (id,user_id,spawned_by,model,created_at,updated_at) "
        "VALUES ('grandchild','user','worker','test/model','t','t')"
    )
    worker = service.ensure_plan("thread", "worker", db=db)
    grandchild = service.ensure_plan("thread", "grandchild", db=db)
    delegated = service.add_node(
        worker.id, kind="task", title="Delegate", acceptance_criteria="Done",
        spawn_kind="claude-code", db=db,
    )
    service.transition_node(delegated.id, "active", db=db)
    mutations.attach_spawned_thread(delegated.id, "grandchild", db=db)
    service.add_node(grandchild.id, kind="task", title="Nested work", acceptance_criteria="Done", db=db)
    db.commit()
    rows = [service._plan_row(db, worker.id), service._plan_row(db, grandchild.id)]
    expected = {row["id"]: projections.plan_state(row["id"], db=db) for row in rows}
    memo = {}
    child_state_batch.prefetch_plan_states(db, rows, memo)
    assert {row["id"]: memo[row["id"]] for row in rows} == expected


def test_concurrent_edit_cannot_change_add_reply_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "plans.sqlite"
    from tests.schema_template import new_database

    new_database(path)
    db = _connection(path)
    helpers.seed_threads(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    child = service.ensure_plan("thread", "worker", db=db)
    node = service.add_node(
        plan.id, kind="task", title="Original task", acceptance_criteria="Verified",
        spawn_kind="claude-code", db=db,
    )
    service.transition_node(node.id, "active", db=db)
    mutations.attach_spawned_thread(node.id, "worker", db=db)
    service.add_node(child.id, kind="task", title="Child task", acceptance_criteria="Verified", db=db)
    db.commit()

    def commit_setup(*args, **kwargs):
        if kwargs["db"].in_transaction:
            kwargs["db"].commit()
        return boundary.mutate(*args, **kwargs)

    monkeypatch.setattr(helpers, "mutate", commit_setup)
    read_complete = threading.Event()
    writer_attempting = threading.Event()
    writer_finished = threading.Event()
    real_many = open_tree_many.load_many
    errors = []

    def concurrent_edit():
        try:
            assert read_complete.wait(10)
            other = _connection(path)
            try:
                rev = helpers.revision(other, node.id)
                writer_attempting.set()
                helpers.plan_update(other, plan.id, "edit", {
                    "node_id": node.id, "expected_revision": rev, "title": "Changed task",
                })
            finally:
                other.close()
        except BaseException as exc:
            errors.append(exc)
            writer_attempting.set()
        finally:
            writer_finished.set()

    def pause_after_child_read(connection, plan_ids):
        rows = real_many(connection, plan_ids)
        if rows and not read_complete.is_set():
            assert connection.in_transaction
            read_complete.set()
            assert writer_attempting.wait(10)
            ticket = write_admission.ticket_for(str(path))
            assert ticket is not None
            deadline = time.monotonic() + 10
            while not ticket._waiters and time.monotonic() < deadline:
                time.sleep(0.005)
            assert ticket._waiters and not writer_finished.is_set()
        return rows

    monkeypatch.setattr(open_tree_many, "load_many", pause_after_child_read)
    writer = threading.Thread(target=concurrent_edit)
    writer.start()
    try:
        reply = helpers.plan_update(db, plan.id, "add", {
            "title": "New task", "kind": "task", "acceptance_criteria": "Verified", "size": "M",
        })
    finally:
        writer.join(15)
    assert not writer.is_alive()
    assert not errors
    assert read_complete.is_set()
    assert "Original task" in str(reply)
    assert "Changed task" not in str(reply)
    assert service.get_node(node.id, db=db).title == "Changed task"
    db.close()
