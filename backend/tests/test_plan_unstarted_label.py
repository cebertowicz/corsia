"""A waiting row reads "Set aside" only once its agent has begun the task (#3867).

A comment task is created already ``active``, so its state alone can't tell a
task nobody has reached from one an agent started and left. An attempt says so,
or a comment answered, or an edit checked, by a run that records none.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from doc_feedback_helpers import add_person_comment, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_answered, feedback_batch_edits, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import side_run_page
from plans import admission, operator_projection, service, status
from plans.boundary import PlanActor

PERSON = PlanActor(None, "owner-token", None, kind="user")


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


def _row(db, node_id: str, thread_id: str = "agent") -> dict:
    plan = operator_projection.read_thread(thread_id, actor=PERSON, db=db)["plans"][0]
    return next(node for node in plan["nodes"] if node["id"] == node_id)


def _pane_reason(db, node_id: str, thread_id: str = "agent") -> str | None:
    """What the person reads on the plan row."""
    return _row(db, node_id, thread_id)["status_reason"]


def _agent_reason(db, node_id: str, thread_id: str = "agent") -> str | None:
    """What the agent reads in its own plan status."""
    plan = service.ensure_plan("thread", thread_id, db=db)
    read = status.read(db, service._plan_row(db, plan.id), actor=PlanActor(thread_id, "owner-token", None))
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


def _stopped_side_run(db, monkeypatch, *, answers_one: bool) -> str:
    """A side run takes a page with two comment threads and stops at a usage limit; return the page's task."""
    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork_id: None)
    artifact_id, root, page, fork_id = side_run_page(db)
    add_person_comment(db, artifact_id)
    working = _row(db, page, "owner")
    assert (working["display"]["label_key"], working["status_reason"]) == ("working", None)
    if answers_one:
        feedback_answered.mark_thread(db, root["id"], "owner")
    with service._write(db):
        assert page_claims.fail_side_run(db, fork_id, at_limit=True)
    assert feedback_answered.unanswered(db, page)
    assert _attempts(db, page) == 0
    return page


def test_a_task_a_side_run_answered_in_part_and_left_never_reads_not_started(db, monkeypatch) -> None:
    """A side run records no attempt; the comment it answered says the task was begun."""
    page = _stopped_side_run(db, monkeypatch, answers_one=True)

    assert _pane_reason(db, page, "owner") == "Set aside"
    assert _agent_reason(db, page, "owner") == "Set aside"

    # The claim row goes at the agent's next break; the answer stays, and so does the line.
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
    assert _pane_reason(db, page, "owner") == "Set aside"


def test_a_task_whose_side_run_stopped_before_answering_anything_reads_not_started(db, monkeypatch) -> None:
    page = _stopped_side_run(db, monkeypatch, answers_one=False)

    assert _pane_reason(db, page, "owner") == "Not started"
    assert _agent_reason(db, page, "owner") == "Not started"


def test_a_task_whose_side_run_only_checked_an_edit_never_reads_not_started(db, monkeypatch) -> None:
    """A clean end marks the edit checked and leaves the unanswered comment, so the task stays open."""
    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork_id: None)
    artifact_id, _root, page, fork_id = side_run_page(db)
    with write_transaction(db, scope="test_unstarted_label") as connection:
        edit = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n")
    deliver_person_comment(db, [edit], artifact_id)
    with write_transaction(db, scope="test_unstarted_label") as connection:
        feedback_answered.give(connection, [edit], run=fork_id)
        page_claims.release_side_run(connection, fork_id, note=None, writes=0, settle=True)
    assert feedback_answered.unanswered(db, page) and not feedback_answered.unchecked_edits(db, page)
    assert page_claims.holder(db, page) is None
    assert _attempts(db, page) == 0

    assert _pane_reason(db, page, "owner") == "Set aside"
    assert _agent_reason(db, page, "owner") == "Set aside"


def _answer_reads(db) -> list[str]:
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        operator_projection.read_thread("agent", actor=PERSON, db=db)
    finally:
        db.set_trace_callback(None)
    return [sql for sql in statements if "i.answered_at IS NOT NULL" in sql]


def test_answers_are_read_once_through_the_index_for_any_number_of_tasks(db) -> None:
    seed_thread(db, "agent")
    add_person_comment(db, seed_document(db, "agent", name="first.md"))
    assert len(_answer_reads(db)) == 1  # the only task has an attempt, so it asks about none

    for index in range(20):
        add_person_comment(db, seed_document(db, "agent", name=f"more-{index}.md"))
    (only,) = _answer_reads(db)
    plan = " ".join(str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN {only}"))
    assert "idx_doc_feedback_batches_delivered_node" in plan and "SCAN b" not in plan and "SCAN i" not in plan
