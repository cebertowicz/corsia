"""An open question follows its task when the task is sent back for changes (#3966).

A send-back closes the submission and carries its work on in a revision. The
question raised on that work is still live, so it moves to the revision in the
same write instead of being withdrawn with the closed submission. Every case
goes through the agent's own ``reject`` and the person's own answer route.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from automation.continuation import runner
from automation.continuation.sources.harvest import HarvestSource
from plans import admission, closure, decisions, mutations, rejection, service
from plans.boundary import mutate
from tests.plan_review_helpers import submit_review_evidence
from tests.test_attention_queue import _actor, _body, _mid, db  # noqa: F401 - shared fixture
from tests.test_decision_lifecycle import (
    _answer,
    _client,
    _metadata,
    _node_state,
    _owner_wakes,
    _queue,
    _state,
)


def _step(db, thread_id: str, title: str = "Write the page", **fields) -> str:
    plan = service.ensure_plan("thread", thread_id, db=db)
    node = service.add_node(
        plan.id, kind="task", title=title, acceptance_criteria="Done", db=db, **fields,
    )
    db.commit()
    return str(node.id)


def _ask(db, thread_id: str, node_id: str, *, reviewer: str | None = None) -> dict:
    """The thread's question on this step, raised to the person when ``reviewer`` is named."""
    decision = decisions.draft(
        service._node_row(db, node_id)["plan_id"], source_node_id=node_id, mutation_id=_mid(),
        actor=_actor(thread_id), provenance="test", db=db, **_body(),
    ).result["decision"]
    if reviewer is not None:
        for operation in (decisions.parent_review, decisions.raise_to_user):
            decision = operation(
                decision["id"], expected_revision=decision["revision"], mutation_id=_mid(),
                actor=_actor(reviewer), provenance="test", db=db,
            ).result["decision"]
    db.commit()
    return decision


def _submit(db, thread_id: str, node_id: str) -> None:
    if service.get_node(node_id, db=db).state == "pending":
        service.transition_node(node_id, "active", actor_id=thread_id, db=db)
    submit_review_evidence(node_id, db=db, actor_id=thread_id)
    db.commit()


def _hand_over(db) -> str:
    """One step of root's, delegated to its worker ``child``."""
    step = _step(db, "root", "Delegate the page", spawn_kind="claude-code")
    service.transition_node(step, "active", db=db)
    service.ensure_plan("thread", "child", db=db)
    mutations.attach_spawned_thread(step, "child", db=db)
    db.commit()
    return step


def _return(db, worker_step: str) -> None:
    """The worker puts its step up for review and the return is harvested."""
    _submit(db, "child", worker_step)
    asyncio.run(runner.sweep(
        "2026-08-01T00:00:00+00:00", db=db, sources=[HarvestSource()],
        deliver=AsyncMock(return_value=True),
    ))


def _send_back(db, thread_id: str, node_id: str, mutation_id: str | None = None) -> str:
    """The agent's own ``reject``; returns the revision it created."""
    node = service._node_row(db, node_id)
    mutate(
        node["plan_id"], "reject",
        {"node_id": node_id, "feedback": "Cover the rest.", "expected_revision": node["revision"]},
        actor=_actor(thread_id), provenance="test", mutation_id=mutation_id or _mid(), db=db,
    )
    db.commit()
    revision, _feedback = rejection._revision_of(db, node_id)
    return str(revision.id)


def _source(db, decision: dict) -> str:
    return _metadata(db, decision["id"])["plan_decision"]["source_node_id"]


def _wait_reasons(db, node_id: str) -> list[str]:
    return [cause["reason_key"] for cause in admission.project(node_id, db=db)["causes"]]


def test_a_raised_question_stays_answerable_on_the_revision(db, monkeypatch):
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)

    revision = _send_back(db, "root", step)

    assert _node_state(db, step) == "closed"
    assert (_state(db, decision["id"]), _source(db, decision)) == ("raised", revision)
    assert "decision_raised" in _wait_reasons(db, revision)
    assert _owner_wakes(db, "root") == []
    client = _client(db, monkeypatch)
    assert _queue(client)["count"] == 1
    # The card the person already had open still answers: its revision did not move.
    response = _answer(client, decision)
    assert response.status_code == 200, response.text
    assert _state(db, decision["id"]) == "answered"
    assert "decision_raised" not in _wait_reasons(db, revision)


def test_a_question_on_a_delegated_step_goes_to_its_revision(db, monkeypatch):
    """The reported case: the lead asked, then sent its worker's result back."""
    delegated = _hand_over(db)
    decision = _ask(db, "root", delegated, reviewer="root")
    _return(db, _step(db, "child"))

    revision = _send_back(db, "root", delegated)

    assert (_state(db, decision["id"]), _source(db, decision)) == ("raised", revision)
    assert "decision_raised" in _wait_reasons(db, revision)
    assert _queue(_client(db, monkeypatch))["count"] == 1
    # The worker still gets the send-back: the question is the lead's, not its own.
    assert service.get_node(revision, db=db).spawned_thread_id == "child"
    worker_step = rejection._revision_worker_step_id(db, revision)
    assert "decision_raised" not in _wait_reasons(db, worker_step)


def test_a_workers_question_goes_to_its_own_revise_step(db, monkeypatch):
    """A worker's open question holds its return, so this one is asked after it."""
    delegated = _hand_over(db)
    worker_step = _step(db, "child")
    _return(db, worker_step)
    decision = _ask(db, "child", worker_step, reviewer="root")

    revision = _send_back(db, "root", delegated)

    revise = rejection._revision_worker_step_id(db, revision)
    assert _node_state(db, worker_step) == "closed"
    assert (_state(db, decision["id"]), _source(db, decision)) == ("raised", revise)
    # The returned step keeps the move, so its waiting still leaves out the person's time.
    moves = db.execute(
        "SELECT json_extract(payload_json,'$.to_node_id') FROM plan_node_events "
        "WHERE node_id=? AND event='decision_moved'", (worker_step,),
    ).fetchall()
    assert [row[0] for row in moves] == [revise]
    client = _client(db, monkeypatch)
    assert _queue(client)["count"] == 1
    assert _answer(client, decision).status_code == 200


def test_a_question_not_yet_raised_can_still_be_raised(db):
    step = _step(db, "root")
    decision = _ask(db, "root", step)
    _submit(db, "root", step)

    revision = _send_back(db, "root", step)

    assert (_state(db, decision["id"]), _source(db, decision)) == ("draft", revision)
    for operation in (decisions.parent_review, decisions.raise_to_user):
        decision = operation(
            decision["id"], expected_revision=decision["revision"], mutation_id=_mid(),
            actor=_actor("root"), provenance="test", db=db,
        ).result["decision"]
    assert decision["state"] == "raised"


def test_each_further_send_back_moves_the_question_on(db):
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    for _round in range(3):
        _submit(db, "root", step)
        step = _send_back(db, "root", step)
        assert (_state(db, decision["id"]), _source(db, decision)) == ("raised", step)


def test_a_replayed_send_back_changes_nothing(db):
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)
    revision = _send_back(db, "root", step)
    before = _metadata(db, decision["id"])

    assert _send_back(db, "root", step) == revision

    assert _metadata(db, decision["id"]) == before


def test_closing_the_revision_withdraws_the_question(db):
    """Only a send-back carries a question on; any other close still ends it."""
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)
    revision = _send_back(db, "root", step)

    closure.close_node(revision, reason="Not needed", actor_id="root", provenance="test", db=db)
    db.commit()

    assert _state(db, decision["id"]) == "invalidated"
    wakes = _owner_wakes(db, "root")
    assert len(wakes) == 1
    assert decision["title"] in json.loads(wakes[0]["metadata"])["summary"]


def test_an_answered_question_stays_with_the_task_it_was_about(db, monkeypatch):
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    assert _answer(_client(db, monkeypatch), decision).status_code == 200
    _submit(db, "root", step)

    _send_back(db, "root", step)

    assert (_state(db, decision["id"]), _source(db, decision)) == ("answered", step)


@pytest.mark.parametrize("asker", ["root", "child"])
def test_another_tasks_question_does_not_move(db, asker):
    other = _step(db, asker, "Other work")
    decision = _ask(db, asker, other, reviewer="root")
    step = _step(db, "root")
    _submit(db, "root", step)

    _send_back(db, "root", step)

    assert (_state(db, decision["id"]), _source(db, decision)) == ("raised", other)
