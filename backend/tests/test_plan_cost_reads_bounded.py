"""The plan cost's turns read asks only for the commitments' own Turns.

Only the turns read is bounded. The effort (receipts) read in
``_user_effort`` is unchanged and still visits the whole receipts table.

The turns read in ``plans.commitment_cost._load`` is bounded to the
commitments' own tasks by ``plan_node_id IN (SELECT id FROM plan_nodes
WHERE commitment_id IN (...))``. A Turn is bound in one statement to the
attempt's node and that node's commitment never changes after the binding,
so the added condition removes no row the old statement kept. The first
test holds the OLD statement as text and runs the NEW code on one fixture
-- two plans, a commitment whose tasks sit in both, turns bound to tasks of
each commitment, and rows of other plans that must not be counted -- and
asserts the figures are equal. The second holds the read's scale budget
(EAS21): it seeks the tasks' Turns through the plan_node_id index and
never visits every Turn.
"""

from __future__ import annotations

import sqlite3

import pytest

from infra.schema import SCHEMA_SQL
from plans import commitment_cost
from tests.plan_writer_authorizer import raw_plan_seed

# The statement as it read before the bound, kept verbatim as text.
OLD_TURNS_SQL = """SELECT id,status,model,context_manifest_id,plan_commitment_id FROM active_turns
            WHERE plan_commitment_id IN ({marks})"""

_NOW = "2026-12-26T00:00:00+00:00"


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA_SQL)
    for thread_id, parent in (("root", None), ("child", "root")):
        connection.execute(
            "INSERT INTO threads (id,user_id,spawned_by,created_at,updated_at) "
            "VALUES (?,'user',?,'" + _NOW + "','" + _NOW + "')",
            (thread_id, parent),
        )
    # Two plans; the child's plan hangs off the root's.
    connection.execute(
        "INSERT INTO plans (id,owner_kind,owner_id,parent_plan_id,created_at,updated_at) "
        "VALUES ('A','thread','root',NULL,'" + _NOW + "','" + _NOW + "'),"
               "('B','thread','child','A','" + _NOW + "','" + _NOW + "')",
    )
    # Commitment C spans both plans: its root in A, a task in B.
    # Commitment D sits in A. Commitment E is another plan's work that must
    # never be counted.
    nodes = (
        # id, plan, commitment, thread of the turn bound to it (None: unbound)
        ("C", "A", "C", "root"),
        ("X", "B", "C", "child"),
        ("D", "A", "D", None),
        ("D1", "A", "D", "root"),
        ("E", "B", "E", None),
        ("E1", "B", "E", "child"),
    )
    with raw_plan_seed(connection):
        for node_id, plan_id, commitment_id, _ in nodes:
            connection.execute(
                "INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,"
                "acceptance_criteria,commitment_id,created_at,updated_at) "
                "VALUES (?,?,0,'task',?,'done when done',?,'" + _NOW + "','" + _NOW + "')",
                (node_id, plan_id, f"task {node_id}", commitment_id),
            )
    # Turns bound to tasks of each commitment, plus other-plan and unbound rows.
    turns = (
        ("T1", "child", "X", "C"),   # commitment C's task in the child's plan
        ("T2", "root", "C", "C"),    # commitment C's root task
        ("T3", "root", "D1", "D"),   # commitment D's task
        ("T4", "child", "E1", "E"),  # another commitment: must not be counted
        ("T5", "root", None, None),  # unbound Turn: must not be counted
    )
    for turn_id, thread_id, node_id, commitment_id in turns:
        # The table CHECK holds every plan column NULL or every one set, and
        # the writers set all five in one statement; the fixture obeys it.
        bound = node_id is not None
        connection.execute(
            "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
            "started_at,boot_epoch,plan_id,plan_node_id,plan_attempt_id,"
            "plan_commitment_id,plan_usage_role) "
            "VALUES (?,? ,0,'m','completed','" + _NOW + "','1',?,?,?,?,?)",
            (
                turn_id, thread_id,
                ("A" if node_id in ("C", "D1") else "B") if bound else None,
                node_id,
                ("att-" + turn_id) if bound else None,
                commitment_id,
                "execution" if bound else None,
            ),
        )
    connection.commit()
    yield connection
    connection.close()


def _rows(rows, key="plan_commitment_id"):
    grouped: dict[str, set] = {}
    for row in rows:
        grouped.setdefault(str(row[key]), set()).add(
            tuple(str(row[name]) for name in row.keys())
        )
    return grouped


def test_bounded_turns_read_returns_the_same_figures(db):
    ids = ("C", "D")
    marks = ",".join("?" for _ in ids)
    old = _rows(
        db.execute(OLD_TURNS_SQL.format(marks=marks), ids)
    )
    loaded = commitment_cost._load(list(ids), db=db)
    new = {
        commitment: {
            tuple(str(row[name]) for name in
                  ("id", "status", "model", "context_manifest_id", "plan_commitment_id"))
            for row in rows
        }
        for commitment, rows in loaded["turns"].items()
    }
    # The fixture really holds the rows the bound must keep and drop: the
    # child plan's task of commitment C is kept, and no other commitment's
    # turn or an unbound Turn appears.
    assert {row[0] for row in new["C"]} == {"T1", "T2"}
    assert {row[0] for row in new["D"]} == {"T3"}
    assert "E" not in new
    assert new == {commitment: {tuple(str(v) for v in row) for row in rows}
                   for commitment, rows in old.items()}


def test_turns_read_seeks_the_tasks_turns_and_never_every_turn(db):
    """Scale budget: the rows visited are the commitments' tasks and their Turns."""
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        commitment_cost._load(["C", "D"], db=db)
    finally:
        db.set_trace_callback(None)
    reads = [sql for sql in statements
             if "FROM active_turns" in sql and "plan_commitment_id IN" in sql]
    assert reads
    for sql in reads:
        plan = [str(row["detail"]) for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
        assert any("idx_active_turns_plan_node" in step for step in plan), plan
        assert not any(step.startswith("SCAN active_turns") for step in plan), plan
