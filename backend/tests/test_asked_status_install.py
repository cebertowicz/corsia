"""An installed checkpoint's plan status carries what was asked as it stands at the install.

The status is prepared before the install's write begins. What was asked lives in the plan
of the agent that handed the work on, so a write there between the two replaces the
prepared status although the worker's own plan did not change.
"""

from __future__ import annotations

import json

import pytest

from infra.checkpoint_snapshots import plan_status_stamp
from plans import delegation, mutations
from tests.asked_helpers import STEPS, attach, piece, run, task
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_status import _receipt, standards, start
from tests.test_checkpoint_snapshot_sections import (
    THREAD, _create_and_capture, _db, _in_the_gap, _install_checkpoint, _record, snap,
)

__all__ = ["snap", "standards"]


@pytest.fixture
def helper(snap):
    """The checkpointed thread as a helper with a task of its own; its connection, piece, run and steps."""
    db = _db()
    thread(db, AUTHOR, user="steve", project=None, spawned_by=None)
    db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (AUTHOR, THREAD))
    db.commit()
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    start(db, task(db, owner=THREAD), THREAD)
    yield db, whole, phase, steps
    db.close()


def _installed() -> dict:
    return json.loads(_record().plan_status_snapshot_json)


def _builds(monkeypatch) -> list[bool]:
    """Every build of the worker's status from here on: whether it ran under the write lock."""
    from plans import status_asked

    real, builds = status_asked.in_hand, []

    def in_hand(db, thread_id, current_id, *, writing=False):
        assert thread_id == THREAD
        builds.append(writing)
        return real(db, thread_id, current_id, writing=writing)

    monkeypatch.setattr(status_asked, "in_hand", in_hand)
    return builds


def _in_the_parents_plan(monkeypatch, change) -> list[bool]:
    """Make ``change`` once in the gap, proving it left the worker's own plan stamp as it was."""
    def write(db):
        before = plan_status_stamp(db, THREAD)
        change(db)
        db.commit()
        assert plan_status_stamp(db, THREAD) == before

    _in_the_gap(monkeypatch, write, times=1)
    return _builds(monkeypatch)


def test_an_edit_of_the_piece_replaces_the_prepared_status(helper, monkeypatch):
    db, whole, _phase, steps = helper
    attach(db, steps["Estimate"], THREAD)
    builds = _in_the_parents_plan(monkeypatch, lambda db_: mutations.edit_node(
        whole.id, acceptance_criteria="Counts Sundays only.", actor_id=AUTHOR, db=db_))

    _install_checkpoint()

    asked = _installed()["asked"]
    assert (asked["acceptance_criteria"], asked["requirements_revision"]) == ("Counts Sundays only.", 2)
    assert builds == [False, False]


def test_an_edit_of_the_runs_own_goal_replaces_the_prepared_status(helper, monkeypatch):
    db, _whole, phase, steps = helper
    attach(db, steps["Estimate"], THREAD)
    builds = _in_the_parents_plan(monkeypatch, lambda db_: mutations.edit_node(
        phase.id, intent="Two pages at most.", actor_id=AUTHOR, db=db_))

    _install_checkpoint()

    assert _installed()["asked"]["run_goal"] == {
        "node_id": phase.id, "requirements_revision": 2, "intent": "Two pages at most."}
    assert builds == [False, False]


def test_a_task_taken_away_replaces_the_prepared_status(helper, monkeypatch):
    db, whole, _phase, steps = helper
    attach(db, steps["Estimate"], THREAD)
    builds = _in_the_parents_plan(monkeypatch, lambda db_: delegation.detach_spawned_thread(
        steps["Estimate"], reason="Doing it myself", actor_id=AUTHOR, db=db_))

    _install_checkpoint()

    assert _installed()["asked"]["node_id"] != whole.id
    assert builds == [False, False]


def test_a_task_newly_handed_over_replaces_the_prepared_status(helper, monkeypatch):
    db, whole, _phase, steps = helper
    _in_the_gap(monkeypatch, lambda db_: attach(db_, steps["Estimate"], THREAD), times=1)
    builds = _builds(monkeypatch)

    _install_checkpoint()

    assert _installed()["asked"]["node_id"] == whole.id
    assert builds == [False, False]


def test_another_step_of_the_same_piece_replaces_the_prepared_status(helper, monkeypatch, standards):
    """What was asked is the same; the standards are the other step's."""
    db, whole, _phase, _steps = helper
    path = standards()
    _phase, steps = run(db, parent=whole, steps=[STEPS[0], {**STEPS[0], "id": "draft", "title": "Draft"}])
    attach(db, steps["Estimate"], THREAD)
    _receipt(db, steps["Draft"], path, "1a2b3c4d" + "0" * 56)

    def swap(db_):
        before = plan_status_stamp(db_, THREAD)
        delegation.detach_spawned_thread(steps["Estimate"], reason="Doing it myself", actor_id=AUTHOR, db=db_)
        attach(db_, steps["Draft"], THREAD)
        assert plan_status_stamp(db_, THREAD) == before

    _in_the_gap(monkeypatch, swap, times=1)

    _install_checkpoint()

    assert _installed()["standards"] == [f"{path} (revision 1a2b3c4d)"]


def test_nothing_changed_keeps_the_prepared_status(helper, monkeypatch):
    db, whole, _phase, steps = helper
    attach(db, steps["Estimate"], THREAD)
    other = task(db, title="Something else")
    builds = _in_the_parents_plan(monkeypatch, lambda db_: mutations.edit_node(
        other, acceptance_criteria="Another list", size="S", actor_id=AUTHOR, db=db_))

    _install_checkpoint()

    assert _installed()["asked"]["node_id"] == whole.id
    assert builds == [False]


def test_an_install_inside_another_write_checks_no_owner_and_names_the_standards_read(
    helper, monkeypatch, standards,
):
    """It carries what was asked; the owner check behind the file list reads every skill from disk."""
    from infra.checkpoints import install
    from infra.database import write_transaction

    db, whole, _phase, steps = helper
    standards()
    attach(db, steps["Estimate"], THREAD)
    _create_and_capture()
    checked: list[str] = []
    for name in ("recorded_owner", "is_allowed_owner", "workflow_owner"):
        monkeypatch.setattr(f"registry.instruction_owners.{name}", lambda *_a, _name=name, **_k: checked.append(_name))

    with write_transaction(db, scope="outer_install"):
        install("cp-1", installed_at="t3", db=db)
    db.commit()

    found = _installed()
    assert checked == []
    assert found["asked"]["node_id"] == whole.id and "acceptance_criteria" in found["asked"]
    assert found["standards"] == f"plan_read(thread_id='{AUTHOR}', node_id='{steps['Estimate']}') lists them"
