"""A waiting row reads "Set aside" only once its agent has picked the task up (#3867).

A comment task is created already ``active``, so its state alone can't tell a
task nobody has reached from one an agent started and left.
"""

from __future__ import annotations

import pytest

from doc_feedback_helpers import add_person_comment, feedback_nodes, seed_document, seed_thread
from infra.database import get_db
from plans import admission, operator_projection, service, status
from plans.boundary import PlanActor

PERSON = PlanActor(None, "owner-token", None, kind="user")
AGENT = PlanActor("agent", "owner-token", None)


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    yield connection
    connection.close()


def _comment_tasks(db) -> tuple[str, str]:
    """Comment on two of the agent's documents; return the task it has in hand and the one that waits."""
    seed_thread(db, "agent")
    for name in ("first.md", "second.md"):
        add_person_comment(db, seed_document(db, "agent", name=name))
    in_hand, waits = (str(node["id"]) for node in feedback_nodes(db, "agent"))
    assert _attempts(db, in_hand) == 1
    assert _attempts(db, waits) == 0
    assert {service.get_node(node_id, db=db).state for node_id in (in_hand, waits)} == {"active"}
    return in_hand, waits


def _attempts(db, node_id: str) -> int:
    return db.execute("SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=?", (node_id,)).fetchone()[0]


def _pane_reason(db, node_id: str) -> str | None:
    """What the person reads on the plan row."""
    plan = operator_projection.read_thread("agent", actor=PERSON, db=db)["plans"][0]
    return next(node["status_reason"] for node in plan["nodes"] if node["id"] == node_id)


def _agent_reason(db, node_id: str) -> str | None:
    """What the agent reads in its own plan status."""
    plan = service.ensure_plan("thread", "agent", db=db)
    read = status.read(db, service._plan_row(db, plan.id), actor=AGENT)
    return next(row["reason"] for row in read["current"]["rows"] if row["id"] == node_id)


def test_a_comment_task_nobody_has_picked_up_reads_not_started(db) -> None:
    in_hand, waits = _comment_tasks(db)

    assert _pane_reason(db, waits) == "Not started"
    assert _agent_reason(db, waits) == "Not started"
    assert _pane_reason(db, in_hand) is None


def test_a_task_its_agent_picked_up_and_left_reads_set_aside(db) -> None:
    in_hand, waits = _comment_tasks(db)
    plan = service.ensure_plan("thread", "agent", db=db)
    with service._write(db):
        admission.release_plan(plan.id, "selection_invalidated", db=db)

    assert _pane_reason(db, in_hand) == "Set aside"
    assert _agent_reason(db, in_hand) == "Set aside"
    assert _pane_reason(db, waits) == "Not started"
