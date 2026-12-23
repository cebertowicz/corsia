"""A comment that joins the document task its agent already holds names that agent to be started.

The delivery writes the agent a wake; a wake nobody drives waits for the next thing that starts the
agent. The first comment on a document always named its agent, through the task's selection.
"""

from __future__ import annotations

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_batches, page_claims
from infra import thread_execution
from infra.database import get_db
from page_claim_helpers import busy_elsewhere
from plan_execution_helpers import open_turn
from plans import public

LATER = "9999-01-01T00:00:00+00:00"


def _reply(db, artifact_id: str, root_id: str, author_kind: str) -> list[str]:
    """One reply, delivered the way its author's replies are; returns the threads named to start."""
    if author_kind == "agent":
        _row, feedback = add_comment(db, artifact_id, author_id="reviewer", author="Reviewer",
                                     parent_id=root_id, submit=True)
        return feedback["woken"]
    add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam", parent_id=root_id)
    return feedback_batches.close_due(LATER, db=db)


def _holding_the_page_task(db) -> tuple[str, dict, str]:
    """The owner took the first comment's task and has read everything sent to it."""
    seed_thread(db, "owner")
    seed_thread(db, "reviewer")
    artifact_id = seed_document(db, "owner")
    root, first = add_person_comment(db, artifact_id)
    assert first["woken"] == ["owner"]
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id='owner'")
    db.commit()
    (node,) = feedback_nodes(db, "owner")
    return artifact_id, root, str(node["id"])


def _queued_wakes(db) -> int:
    return db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' "
                      "AND delivery_state='queued'").fetchone()[0]


@pytest.mark.parametrize("author_kind", ["user", "agent"])
def test_a_reply_that_joins_an_idle_agents_task_names_it_to_start(isolated_db, author_kind):
    db = get_db()
    try:
        artifact_id, root, node_id = _holding_the_page_task(db)

        woken = _reply(db, artifact_id, root["id"], author_kind)

        assert [str(node["id"]) for node in feedback_nodes(db, "owner")] == [node_id]
        assert _queued_wakes(db) == 1
        assert woken == ["owner"]
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("author_kind", ["user", "agent"])
async def test_an_agent_already_running_is_asked_for_its_boundary_not_started_again(
    isolated_db, monkeypatch, author_kind,
):
    """The callers' own start finds the turn running, so it asks that turn to take the wake when it safely can."""
    boundaries: list[str] = []

    async def boundary(thread_id: str) -> None:
        boundaries.append(thread_id)

    monkeypatch.setattr(thread_execution, "_request_active_boundary", boundary)
    db = get_db()
    try:
        artifact_id, root, _node_id = _holding_the_page_task(db)
        turn = open_turn(db, "owner")

        woken = _reply(db, artifact_id, root["id"], author_kind)
        assert woken == ["owner"]
        await public.drive_threads(woken)

        assert boundaries == ["owner"]
        assert [row[0] for row in db.execute("SELECT id FROM active_turns WHERE thread_id='owner'")] == [turn.turn_id]
        assert _queued_wakes(db) == 1
    finally:
        db.close()


def test_a_reply_a_side_run_takes_does_not_start_the_main_run(isolated_db, monkeypatch):
    """The agent is running on unrelated work: the side run hears the reply and main is sent no wake."""
    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    db = get_db()
    try:
        artifact_id, root, nodes = busy_elsewhere(db)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (nodes["page"]["id"],))
        db.commit()
        open_turn(db, "owner")

        assert _reply(db, artifact_id, root["id"], "user") == []

        assert len(started) == 1
    finally:
        db.close()
