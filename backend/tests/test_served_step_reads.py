"""A read of whole plans finds the step each worker's plan was delegated from once per plan."""
from __future__ import annotations

import sqlite3

import pytest

from core.correction_attribution import served_step_sql
from core.measurement_scope import MeasurementScope
from core.workflow_builtin_operands import scoped_runs
from core.workflow_verdict_read import _nodes
from tests.plan_writer_authorizer import raw_plan_seed

SIZE = 300
#: Every read of whole plans that carries ``served_step``.
READS = {
    "scope": lambda db: scoped_runs(db, "steve", MeasurementScope("all", None))[0],
    "workflows": lambda db: _nodes(db, workflow_refs=["close"]),
    "plans": lambda db: _nodes(db, plan_ids=["root-plan", "worker-plan", "other-plan"]),
    "every plan": _nodes,
}
#: Reads that name what they want, so their work must follow that and not the whole plans table.
NARROW_READS = {
    "one agent": lambda db: scoped_runs(db, "steve", MeasurementScope("all", "other"))[0],
    "plans": READS["plans"],
}


@pytest.fixture
def reused_worker(isolated_db):
    """A worker attached ``SIZE`` times, by two steps in turn, with ``SIZE`` top-level tasks and one below."""
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        db.executemany("INSERT INTO threads (id,user_id,title,parent_thread_id,created_at,updated_at) "
                       "VALUES (?,'steve',?,?,'t','t')",
                       [("root", "Root", None), ("worker", "Worker", "root"), ("other", "Other", None)])
        db.executemany("INSERT INTO plans (id,owner_kind,owner_id,parent_plan_id,state,revision,created_at,updated_at) "
                       "VALUES (?,'thread',?,?,'active',1,'t','t')",
                       [("root-plan", "root", None), ("worker-plan", "worker", "root-plan"),
                        ("other-plan", "other", None)])
        nodes = [("first", "root-plan", None, "worker"), ("second", "root-plan", None, "worker"),
                 ("alone", "other-plan", None, None),
                 *((f"top-{i}", "worker-plan", None, None) for i in range(SIZE)),
                 ("below", "worker-plan", "top-0", None)]
        with raw_plan_seed(db):
            db.executemany(
                "INSERT INTO plan_nodes (id,plan_id,parent_id,spawned_thread_id,order_key,kind,title,acceptance_criteria,"
                "state,size,workflow_ref,commitment_id,requirements_revision,revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,'task','Task','Done','pending','S','close',?,1,1,'t','t')",
                [(*node, order, node[0]) for order, node in enumerate(nodes)])
            db.executemany(
                "INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                "VALUES (?,?,'test','spawned_thread_attached','{\"child_plan_id\":\"worker-plan\"}',?)",
                [(f"attach-{i}", ("first", "second")[i % 2], f"2026-10-07T09:{i // 60:02}:{i % 60:02}Z")
                 for i in range(SIZE)])
        db.commit()
        yield db


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_the_step_is_the_one_the_newest_attachment_rule_gives(reused_worker, read) -> None:
    rule = {row["id"]: row["step"] for row in reused_worker.execute(
        f"SELECT n.id,{served_step_sql('n')} AS step FROM plan_nodes n")}
    steps = {row["id"]: row["served_step"] for row in read(reused_worker)}

    assert steps == rule
    assert steps["top-0"] == steps[f"top-{SIZE - 1}"] == "second"
    assert steps["below"] is steps["alone"] is steps["first"] is None


def steps_taken(db: sqlite3.Connection, read) -> int:
    """How many SQLite steps a read takes, to the nearest hundred."""
    steps = 0

    def count_steps() -> int:
        nonlocal steps
        steps += 100
        return 0

    db.set_progress_handler(count_steps, 100)
    read(db)
    db.set_progress_handler(None, 0)
    return steps


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_the_attachments_are_not_walked_again_for_every_task(reused_worker, read) -> None:
    """Walking them per task takes at least one SQLite step for each task and attachment pair."""
    assert steps_taken(reused_worker, read) < SIZE * SIZE


@pytest.mark.parametrize("read", NARROW_READS.values(), ids=NARROW_READS)
def test_a_narrow_read_does_not_grow_with_plans_it_did_not_ask_for(reused_worker, read) -> None:
    """Visiting each unrelated plan takes at least one SQLite step for it.

    They belong to another user, because the scope rule itself walks every thread of the reader's own.
    """
    before = steps_taken(reused_worker, read)
    unrelated = 5_000
    reused_worker.executemany(
        "INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,'someone-else','Unrelated','t','t')",
        [(f"unrelated-{i}",) for i in range(unrelated)])
    reused_worker.executemany(
        "INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
        "VALUES (?,'thread',?,'active',1,'t','t')",
        [(f"unrelated-plan-{i}", f"unrelated-{i}") for i in range(unrelated)])
    assert steps_taken(reused_worker, read) < before + unrelated
