"""Questions an earlier send-back withdrew: at startup the agent that asked gets the notice it missed (#3966).

Each case is made by the real send-back with the move switched off, and, for a question withdrawn
before #3504, with the notice switched off too."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

import pytest

from infra.thread_recovery import recover_threads
from plans import closure, decision_lifecycle, service
from plans import withdrawn_question_notice as notice
from tests.test_attention_queue import db  # noqa: F401 - shared fixture
from tests.test_decision_lifecycle import _answer, _archive, _client, _owner_wakes, _state
from tests.test_question_follows_send_back import (
    _ask,
    _hand_over,
    _return,
    _send_back,
    _step,
    _submit,
)


@contextmanager
def _before_the_fix(*, told: bool = False):
    """Close tasks as the old code did; ``told`` keeps the notice #3504 added."""
    with pytest.MonkeyPatch.context() as old:
        old.setattr(decision_lifecycle, "move_open_to_revision", lambda *_args, **_kwargs: None)
        if not told:
            old.setattr(decision_lifecycle, "_tell_owner", lambda *_args, **_kwargs: None)
        yield


def _lost(db, *, told: bool = False) -> tuple[dict, str]:
    """A question withdrawn by a send-back, and the open revision its work went on in."""
    step = _step(db, "root")
    decision = _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)
    with _before_the_fix(told=told):
        revision = _send_back(db, "root", step)
    assert _state(db, decision["id"]) == "invalidated"
    return decision, revision


def _start(db) -> int:
    found = notice.tell_agents_of_withdrawn_questions(db=db)
    db.commit()
    return found


def test_the_agent_is_told_once_and_the_question_stays_withdrawn(db):
    decision, _revision = _lost(db)
    assert _owner_wakes(db, "root") == []

    assert _start(db) == 1
    [wake] = _owner_wakes(db, "root")
    assert decision["title"] in wake["content"]
    assert "raise it again from an open task" in wake["content"]
    assert _state(db, decision["id"]) == "invalidated"

    assert _start(db) == 0
    assert len(_owner_wakes(db, "root")) == 1


def test_an_agent_told_at_the_withdrawal_is_not_told_again(db):
    _lost(db, told=True)
    assert len(_owner_wakes(db, "root")) == 1
    assert _start(db) == 0


def test_the_same_start_delivers_it(db):
    """The pass only queues; boot recovery then starts the agent's Turn."""
    _lost(db)
    _start(db)
    recovered = recover_threads(
        boot_epoch="this-boot", recovered_at="2026-08-01T00:00:00+00:00",
        successor_id=lambda thread_id: f"next-{thread_id}", db=db)
    assert "root" in [batch.thread_id for batch in recovered.batches]


def test_a_workers_question_is_reported_to_the_worker(db):
    """Its returned step has no revision of its own: the work goes on in its one Revise step."""
    delegated = _hand_over(db)
    worker_step = _step(db, "child")
    _return(db, worker_step)
    _ask(db, "child", worker_step, reviewer="root")
    with _before_the_fix():
        _send_back(db, "root", delegated)

    assert _start(db) == 1
    assert len(_owner_wakes(db, "child")) == 1
    assert _owner_wakes(db, "root") == []


def test_a_question_whose_work_goes_on_in_the_item_above_is_reported(db):
    """The step's own revision is done, then the item that holds it is sent back: the work is open there."""
    plan_id = service.ensure_plan("thread", "root", db=db).id
    above = str(service.add_node(plan_id, kind="phase", title="The page", acceptance_criteria="Done", db=db).id)
    step = _step(db, "root", parent_id=above)
    _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)
    with _before_the_fix():
        revision = _send_back(db, "root", step)
    _submit(db, "root", revision)
    service.transition_node(
        revision, "accepted", actor_id="root", db=db, verification_result="passed", verified_by="root")
    db.commit()
    assert _start(db) == 0

    _submit(db, "root", above)
    _send_back(db, "root", above)
    assert _start(db) == 1
    assert len(_owner_wakes(db, "root")) == 1


def test_a_question_whose_work_has_ended_is_left_alone(db):
    _decision, revision = _lost(db)
    closure.close_node(revision, reason="Not needed", actor_id="root", provenance="test", db=db)
    db.commit()
    assert _start(db) == 0


def test_a_question_on_a_task_closed_for_good_is_left_alone(db):
    step = _step(db, "root")
    _ask(db, "root", step, reviewer="root")
    with _before_the_fix():
        closure.close_node(step, reason="Not needed", actor_id="root", provenance="test", db=db)
        db.commit()
    assert _start(db) == 0


def test_a_question_the_person_never_saw_is_left_alone(db):
    step = _step(db, "root")
    _ask(db, "root", step)
    _submit(db, "root", step)
    with _before_the_fix():
        _send_back(db, "root", step)
    assert _start(db) == 0


@pytest.mark.parametrize("answered", [False, True], ids=["still open", "answered"])
def test_a_question_asked_again_stands_for_the_lost_one(db, monkeypatch, answered):
    _decision, revision = _lost(db)
    again = _ask(db, "root", revision, reviewer="root")
    if answered:
        assert _answer(_client(db, monkeypatch), again).status_code == 200
    assert _start(db) == 0


def test_an_earlier_answer_does_not_stand_for_a_later_question(db, monkeypatch):
    step = _step(db, "root")
    earlier = _ask(db, "root", step, reviewer="root")
    assert _answer(_client(db, monkeypatch), earlier).status_code == 200
    _ask(db, "root", step, reviewer="root")
    _submit(db, "root", step)
    with _before_the_fix():
        _send_back(db, "root", step)
    assert _start(db) == 1


def test_a_question_open_beside_the_lost_one_does_not_stand_for_it(db, monkeypatch):
    """It was asked later, but before the send-back, so it can't be the lost one asked again."""
    step = _step(db, "root")
    lost = _ask(db, "root", step, reviewer="root")
    beside = _ask(db, "root", step, reviewer="root")
    assert _answer(_client(db, monkeypatch), beside).status_code == 200
    _submit(db, "root", step)
    with _before_the_fix():
        _send_back(db, "root", step)
    assert _state(db, lost["id"]) == "invalidated"
    assert _start(db) == 1


@pytest.mark.parametrize(("asked_again", "told"), [(0, 2), (1, 2), (2, 0)])
def test_one_question_asked_again_stands_for_only_one_of_two_lost(db, asked_again, told):
    """Nothing stored says which of the two was asked again, so the agent is told of both."""
    step = _step(db, "root")
    lost = [_ask(db, "root", step, reviewer="root") for _ in range(2)]
    _submit(db, "root", step)
    with _before_the_fix():
        revision = _send_back(db, "root", step)
    assert [_state(db, decision["id"]) for decision in lost] == ["invalidated"] * 2
    for _ in range(asked_again):
        _ask(db, "root", revision, reviewer="root")
    assert _start(db) == told
    assert _start(db) == 0


def test_a_question_asked_again_for_one_its_agent_was_told_of_does_not_hide_an_earlier_one(db):
    _earlier, revision = _lost(db)
    told_of = _ask(db, "root", revision, reviewer="root")
    _submit(db, "root", revision)
    with _before_the_fix(told=True):
        latest = _send_back(db, "root", revision)
    assert _state(db, told_of["id"]) == "invalidated"
    assert len(_owner_wakes(db, "root")) == 1
    _ask(db, "root", latest, reviewer="root")
    assert _start(db) == 1


def test_an_archived_agent_is_not_woken(db):
    _lost(db)
    _archive(db, "root")
    assert _start(db) == 0
    assert _owner_wakes(db, "root") == []


def test_a_paused_plan_keeps_the_notice(db):
    _decision, revision = _lost(db)
    db.execute("UPDATE plans SET state='paused' WHERE id=?", (service._node_row(db, revision)["plan_id"],))
    db.commit()
    assert _start(db) == 1
    assert len(_owner_wakes(db, "root")) == 1


def test_a_failed_pass_is_logged_and_does_not_stop_the_start(monkeypatch):
    import app_startup_init
    from plans import public

    logged: list[str] = []

    class Logger:
        def exception(self, message, *_args):
            logged.append(message)

    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(public, "tell_agents_of_withdrawn_questions", boom)
    app_startup_init._tell_agents_of_withdrawn_questions(Logger())
    assert len(logged) == 1


def test_a_stored_row_that_cannot_be_read_does_not_stop_the_others(db):
    decision, _revision = _lost(db)
    other = _ask(db, "root", _step(db, "root", "Other work"))
    db.execute("UPDATE artifact_identities SET metadata='{' WHERE type='plan-decision' AND external_id=?",
               (other["id"],))
    db.commit()
    assert _start(db) == 1
    assert json.loads(_owner_wakes(db, "root")[0]["metadata"])["summary"].endswith(f"“{decision['title']}”")
