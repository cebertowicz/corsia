"""An attempt's start or release reaches the agent's break only once it has committed (O12, O42).

``admission_attempts.insert`` and ``release`` are reached from five sites in ``plans.admission``:
``select`` (the insert, and the release of an invalid selection it replaces), ``release``,
``release_plan`` and ``reconcile_plan`` (an invalid selection). Each test drives one site through
the write that owns it in production and checks, from a second connection, that the break saw the
transition already committed. A transaction no ``write_transaction`` owns has no commit to wait
for: its break is skipped with a warning and the transition still commits.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid

import pytest

import infra.database as database
from event_routing_helpers import mk_session
from infra.database import get_db, write_transaction
from plan_execution_helpers import add_task, thread_actor
from plans import admission, lifecycle, service
from plans.boundary import mutate


@pytest.fixture
def breaks(monkeypatch):
    """Each break as (thread, node, kind, the node's attempts as a second connection read them)."""
    seen: list[tuple[str, str, str, list[tuple]]] = []

    def record(executor: str, node_id: str, kind: str) -> None:
        other = sqlite3.connect(str(database.DB_PATH))
        try:
            rows = other.execute(
                "SELECT executor_thread_id, release_reason FROM plan_node_attempts "
                "WHERE node_id=? ORDER BY attempt_ordinal", (node_id,),
            ).fetchall()
        finally:
            other.close()
        seen.append((executor, node_id, kind, rows))

    monkeypatch.setattr("doceditor.page_breaks.on_break", record)
    return seen


def _plan(thread_id: str, *titles: str):
    mk_session(thread_id)
    db = get_db()
    try:
        plan = service.ensure_plan("thread", thread_id, db=db)
        nodes = [add_task(db, plan.id, title) for title in titles]
        db.commit()
        return plan, nodes
    finally:
        db.close()


def _mutate(thread_id: str, plan_id: str, operation: str, params: dict):
    db = get_db()
    try:
        return mutate(plan_id, operation, params, actor=thread_actor(thread_id), provenance="test",
                      mutation_id=uuid.uuid4().hex, db=db).result
    finally:
        db.close()


def _revision(node_id: str) -> int:
    db = get_db()
    try:
        return int(service._node_row(db, node_id)["revision"])
    finally:
        db.close()


def _started(thread_id: str, plan_id: str, node_id: str) -> None:
    _mutate(thread_id, plan_id, "start", {"node_id": node_id, "expected_revision": _revision(node_id)})


def _invalidate(node_id: str) -> None:
    """The task's requirements moved on under its open attempt, so the selection is no longer valid."""
    db = get_db()
    try:
        db.execute("UPDATE plan_nodes SET requirements_revision=requirements_revision+1 WHERE id=?", (node_id,))
        db.commit()
    finally:
        db.close()


def test_a_start_through_the_plan_tool_breaks_after_its_attempt_committed(isolated_db, breaks):
    """``select`` -> ``insert``, owned by ``boundary.mutate``'s write."""
    plan, (node,) = _plan("owner", "Work")

    _started("owner", plan.id, node.id)

    assert breaks == [("owner", node.id, "start", [("owner", None)])]


def test_a_release_through_the_plan_tool_breaks_after_it_committed(isolated_db, breaks):
    """``release`` -> ``admission_attempts.release``, owned by ``boundary.mutate``'s write."""
    plan, (node,) = _plan("owner", "Work")
    _started("owner", plan.id, node.id)
    breaks.clear()

    _mutate("owner", plan.id, "close_node", {"node_id": node.id, "expected_revision": _revision(node.id),
                                             "reason": "not needed"})

    ((thread, node_id, kind, rows),) = [b for b in breaks if b[2] == "release"]
    assert (thread, node_id, kind) == ("owner", node.id, "release")
    assert rows[0][1] is not None


def test_a_plan_pause_releases_every_selection_and_breaks_after_it_committed(isolated_db, breaks):
    """``release_plan`` -> ``release``, owned by the plan write (``plan_write.transaction``)."""
    plan, (node,) = _plan("owner", "Work")
    _started("owner", plan.id, node.id)
    breaks.clear()
    db = get_db()
    try:
        with service._write(db):
            lifecycle.transition(plan.id, "paused", expected_revision=service._plan_row(db, plan.id)["revision"],
                                 actor_id="user-1", provenance="test", db=db)
        assert db.in_transaction is False
    finally:
        db.close()

    assert breaks == [("owner", node.id, "release", [("owner", "plan_paused")])]


def test_reconciling_an_invalid_selection_breaks_once_for_its_release_and_once_for_the_new_start(
        isolated_db, breaks):
    """``reconcile_plan`` -> ``release`` then ``select`` -> ``insert``, in one owned write."""
    plan, (node,) = _plan("owner", "Work")
    _started("owner", plan.id, node.id)
    _invalidate(node.id)
    breaks.clear()
    db = get_db()
    try:
        with write_transaction(db, scope="test_reconcile"):
            admission.reconcile_plan(plan.id, actor_id=None, provenance="test", db=db)
    finally:
        db.close()

    both = [("owner", "selection_invalidated"), ("owner", None)]
    assert breaks == [("owner", node.id, "release", both), ("owner", node.id, "start", both)]


def test_selecting_over_an_invalid_selection_breaks_for_its_release_and_its_start(isolated_db, breaks):
    """``select`` releases the invalid attempt it replaces, then inserts, in one owned write."""
    plan, (node,) = _plan("owner", "Work")
    _started("owner", plan.id, node.id)
    _invalidate(node.id)
    breaks.clear()
    db = get_db()
    try:
        with write_transaction(db, scope="test_select"):
            admission.select(node.id, actor_id="owner", provenance="test", db=db)
    finally:
        db.close()

    both = [("owner", "selection_invalidated"), ("owner", None)]
    assert breaks == [("owner", node.id, "release", both), ("owner", node.id, "start", both)]


def test_a_transaction_no_write_transaction_owns_skips_the_break_with_a_warning(isolated_db, breaks, caplog):
    """The guard: nothing would report this commit, so the break is skipped, never the transition."""
    plan, (node,) = _plan("owner", "Work")
    db = get_db()
    try:
        db.execute("BEGIN")
        with caplog.at_level(logging.WARNING, logger="plans.admission_attempts"):
            admission.activate(node.id, expected_revision=node.revision, actor_id="owner", provenance="test", db=db)
        db.commit()
        opened = db.execute("SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=?", (node.id,)).fetchone()[0]
    finally:
        db.close()

    assert opened == 1
    assert breaks == []
    (record,) = [r for r in caplog.records if r.name == "plans.admission_attempts"]
    assert record.getMessage() == (
        f"page break not scheduled thread=owner node={node.id} kind=start: no owned transaction")
