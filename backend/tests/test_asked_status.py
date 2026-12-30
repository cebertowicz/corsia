"""The plan status after a memory cut carries what was asked and the step's standards.

An agent reads the goal and done-when list of the piece of work it has in hand, and a
helper those of the task it was handed, whether or not it has a task of its own. The
standards of the step come beside them by path. What does not fit gives way to its
read, never to a trimmed text. Every other plan status stays as it was.
"""

from __future__ import annotations

import json
import logging

import pytest

from plans import admission, service, status_context
from plans.boundary import PlanActor
from tests.asked_helpers import (
    DONE, GOAL, PUBLIC, RUN_GOAL, STEPS, attach, piece, run, task,
)
from tests.child_parent_notice_helpers import begin_worker_turn, db
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR
from tests.test_asked_back_in_hand import APPLIES

__all__ = ["db"]

CLOCK = "2026-08-01T00:00:00+00:00"
DIFFER = "If you have seen this task at another requirements_revision, the highest one is current."
HOW = (
    "intent and acceptance_criteria are the task's and current: they win where run_goal conflicts. "
    "A condition only in run_goal still applies; name it in your result."
)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    """One clock for every read, so two statuses of the same plan compare byte for byte."""
    from plans import status_context as module

    real = module.projection
    monkeypatch.setattr(module, "projection", lambda *args, **kwargs: real(*args, **{**kwargs, "clock": CLOCK}))


@pytest.fixture
def standards(tmp_path, monkeypatch):
    """Write a workflow's standards file, registered to the scope's lead unless ``owner`` says otherwise."""
    from core import step_standards

    owners: dict[str, str] = {}
    monkeypatch.setattr(step_standards, "_scope_roots", lambda _db, _owner: [("workspace", "workspace", tmp_path)])
    monkeypatch.setattr("registry.instruction_owners.recorded_owner", lambda path, db: owners[str(path)])
    monkeypatch.setattr("registry.instruction_owners.workflow_owner", lambda file, db, workflows=None: None)
    monkeypatch.setattr("registry.instruction_owners.get_scope_coordinator", lambda *_a, **_k: "lead")

    def write(name: str = "general-work", owner: str = "lead") -> str:
        path = tmp_path / "shared" / "standards" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Be careful.\n")
        owners[str(path)] = owner
        return str(path)

    return write


def _actor(thread_id: str) -> PlanActor:
    return PlanActor(thread_id, "user-1", "project-1")


def status(db, thread_id: str = AUTHOR) -> dict:
    """The status a checkpoint of ``thread_id`` freezes, as it is delivered."""
    from plans.current import read_checkpoint_status

    return json.loads(status_context.render(read_checkpoint_status(actor=_actor(thread_id), db=db)))


def todays(db, thread_id: str = AUTHOR) -> dict:
    """The same thread's status as every other reader of it gets it."""
    row = db.execute("SELECT * FROM plans WHERE owner_kind='thread' AND owner_id=?", (thread_id,)).fetchone()
    return json.loads(status_context.render(status_context.projection(db, row, actor=_actor(thread_id))))


def start(db, node_id: str, thread_id: str = AUTHOR) -> None:
    admission.activate(
        node_id, expected_revision=service._node_row(db, node_id)["revision"], actor_id=thread_id,
        provenance="test", db=db,
    )
    db.commit()


def whole_block(node, *, goal: str = GOAL, done: str = DONE, run_goal: dict | None = None) -> dict:
    block = {
        "node_id": node.id, "title": node.title, "requirements_revision": node.requirements_revision,
        "intent": goal, "acceptance_criteria": done, "if_revisions_differ": DIFFER,
        "applies_to_your_work": APPLIES,
    }
    return block if run_goal is None else {**block, "run_goal": run_goal, "how_to_read": HOW}


def run_block(phase, goal: str = RUN_GOAL) -> dict:
    return {"node_id": phase.id, "requirements_revision": 1, "intent": goal}


def assert_only_adds(db, thread_id: str, *keys: str) -> dict:
    """``keys`` were added beside today's status and nothing else changed; returns the status."""
    found = status(db, thread_id)
    assert set(found) - set(todays(db, thread_id)) == set(keys)
    assert {key: value for key, value in found.items() if key not in keys} == todays(db, thread_id)
    return found


# --- which piece ---


def test_an_agents_plain_task_in_hand_is_its_own_piece(db):
    node_id = task(db, intent="Know the takings.")
    start(db, node_id)

    found = assert_only_adds(db, AUTHOR, "asked")

    assert found["current_task"]["id"] == node_id
    node = service.get_node(node_id, db=db)
    assert found["asked"] == whole_block(node, goal="Know the takings.", done="Count the tills: done")


def test_an_agents_workflow_step_in_hand_carries_the_piece_and_the_runs_own_goal(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    start(db, steps["Estimate"])

    found = assert_only_adds(db, AUTHOR, "asked")

    assert found["current_task"]["id"] == steps["Estimate"]
    assert found["asked"] == whole_block(whole, run_goal=run_block(phase))


def test_a_helper_with_no_task_of_its_own_gets_the_task_it_was_handed(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")

    found = assert_only_adds(db, "helper", "asked")

    assert found["no_current_task"] is True
    assert found["asked"] == whole_block(whole, run_goal=run_block(phase))


def test_a_helper_with_its_own_task_and_its_helper_get_the_same_piece(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")
    start(db, own, "helper")
    assert status(db, "helper")["current_task"]["id"] == own
    assert status(db, "helper")["asked"] == whole_block(whole, run_goal=run_block(phase))

    attach(db, own, "second", sender="helper")
    assert status(db, "second")["asked"] == whole_block(whole, run_goal=run_block(phase))


def test_nothing_in_hand_and_nothing_handed_adds_neither_key(db, standards):
    standards()
    run(db, parent=piece(db))
    assert status(db)["current_task"] is None

    assert_only_adds(db, AUTHOR)


# --- a review whose findings are posted in public ---


def _public_review(db, *, reviewer: str = "reviewer"):
    whole = piece(db)
    phase, steps = run(db, parent=whole, steps=PUBLIC)
    start(db, steps["Review"])
    attach(db, steps["Review"], reviewer, version="v1")
    return whole, phase, steps


def test_a_public_reviewer_and_its_helper_get_todays_status(db, standards):
    standards()
    _whole, _phase, _steps = _public_review(db)
    assert_only_adds(db, "reviewer")

    own = task(db, owner="reviewer")
    start(db, own, "reviewer")
    assert status(db, "reviewer")["current_task"]["id"] == own
    assert_only_adds(db, "reviewer")

    attach(db, own, "second", sender="reviewer")
    assert_only_adds(db, "second")


def test_a_finished_public_reviewer_on_another_step_of_the_piece_gets_todays_status(db, standards):
    standards()
    whole, _phase, steps = _public_review(db)
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (steps["Review"],))
    db.commit()
    _phase, later = run(db, parent=whole, goal="Second run's goal.")
    attach(db, later["Estimate"], "reviewer")

    assert_only_adds(db, "reviewer")


def test_the_author_whose_current_task_is_that_review_gets_the_block(db, standards):
    path = standards()
    whole, phase, steps = _public_review(db, reviewer="worker")
    start(db, task(db, owner="worker"), "worker")
    begin_worker_turn(db)
    db.commit()

    found = assert_only_adds(db, AUTHOR, "asked", "standards")

    assert found["current_task"]["id"] == steps["Review"]
    assert found["asked"] == whole_block(whole, run_goal=run_block(phase))
    assert found["standards"] == [path]


def test_a_helper_whose_own_plan_holds_a_public_review_gets_the_block(db):
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    _own, own_steps = run(db, owner="helper", goal="Helper's own goal.", steps=PUBLIC)
    start(db, own_steps["Review"], "helper")

    asked = status(db, "helper")["asked"]

    assert asked["node_id"] == whole.id
    assert asked["run_goal"]["intent"] == "Helper's own goal."


# --- standards ---


def _receipt(db, node_id: str, path: str, sha: str) -> None:
    db.execute(
        "INSERT INTO step_standards_receipts (id,node_id,thread_id,scope_kind,scope_id,path,sha256,bytes,created_at,kind)"
        " VALUES (?,?,'t','workspace','workspace',?,?,1,'t','delivered')", (f"r-{node_id}-{sha[:4]}", node_id, path, sha),
    )
    db.commit()


def test_standards_name_the_file_and_the_revision_this_step_was_sent(db, standards):
    path = standards()
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])
    assert status(db)["standards"] == [path]

    _receipt(db, steps["Review"], path, "f" * 64)
    assert status(db)["standards"] == [path]

    _receipt(db, steps["Estimate"], path, "1a2b3c4d" + "0" * 56)
    assert status(db)["standards"] == [f"{path} (revision 1a2b3c4d)"]


def test_a_helper_gets_the_standards_of_the_step_it_was_handed(db, standards):
    path = standards()
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    _receipt(db, steps["Estimate"], path, "1a2b3c4d" + "0" * 56)
    sent = [f"{path} (revision 1a2b3c4d)"]
    assert status(db, "helper")["standards"] == sent

    start(db, task(db, owner="helper"), "helper")
    assert status(db, "helper")["standards"] == sent


def test_a_helpers_own_workflow_step_wins_over_the_handed_one(db, standards):
    standards()
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    _own, own_steps = run(db, owner="helper")
    start(db, own_steps["Estimate"], "helper")
    path = standards()
    _receipt(db, steps["Estimate"], path, "a" * 64)
    _receipt(db, own_steps["Estimate"], path, "b" * 64)

    assert status(db, "helper")["standards"] == [f"{path} (revision bbbbbbbb)"]


@pytest.mark.parametrize("owner", [None, "someone-else"])
def test_no_attached_file_adds_no_standards(db, standards, owner):
    if owner is not None:
        standards(owner=owner)
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])

    assert_only_adds(db, AUTHOR, "asked")


def test_naming_the_files_reads_no_text(db, standards, monkeypatch):
    path = standards()
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])

    def refuse(*_args):
        raise AssertionError("a standards file was read")

    monkeypatch.setattr("core.step_standards._read", refuse)
    assert status(db)["standards"] == [path]


# --- failure ---


def _logged(caplog) -> list[str]:
    return [record.message for record in caplog.records if record.name == "plans.status_asked"]


def test_a_failed_lookup_of_what_was_asked_leaves_the_rest(db, standards, monkeypatch, caplog):
    standards()
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])
    assert "asked" in status(db)

    def boom(*_args, **_kwargs):
        raise RuntimeError("lookup broke")

    monkeypatch.setattr("plans.asked._trail", boom)
    with caplog.at_level(logging.WARNING):
        assert_only_adds(db, AUTHOR)
    assert _logged(caplog) == [
        f"what was asked could not be read for the plan status of thread {AUTHOR}"]


def test_a_failed_lookup_of_the_standards_leaves_the_rest(db, standards, monkeypatch, caplog):
    standards()
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])
    assert "standards" in status(db)

    def boom(*_args, **_kwargs):
        raise OSError("disk went away")

    monkeypatch.setattr("core.step_standards._candidate_paths", boom)
    with caplog.at_level(logging.WARNING):
        assert_only_adds(db, AUTHOR, "asked")
    assert _logged(caplog) == [
        f"standards could not be read for the plan status of thread {AUTHOR}"]


# --- everyone else ---


def test_the_status_sent_during_a_conversation_carries_neither(db, standards):
    standards()
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    start(db, steps["Estimate"])
    assert {"asked", "standards"} <= set(status(db))

    line, _revision = status_context.compute_status(db, service._plan_row(db, whole.plan_id))

    assert json.loads(line.removeprefix("Current plan status: ")) == todays(db)
    assert not {"asked", "standards"} & set(todays(db))


def test_no_read_scans_plan_nodes(db):
    from infra.checkpoint_snapshots import prepared_status_stamp
    from plans.current import read_checkpoint_status

    _phase, steps = run(db, parent=piece(db), steps=[STEPS[0], PUBLIC[1]])
    attach(db, steps["Estimate"], "helper")
    start(db, task(db, owner="helper"), "helper")
    for read in (
        lambda: read_checkpoint_status(actor=_actor("helper"), db=db),
        lambda: prepared_status_stamp(db, "helper", {"current_task": None}),
    ):
        statements: list[str] = []
        db.set_trace_callback(statements.append)
        try:
            read()
        finally:
            db.set_trace_callback(None)
        reads = [sql for sql in statements if "plan_nodes" in sql]
        assert any("spawned_thread_id=" in sql for sql in reads)
        scans = {
            row["detail"] for sql in reads if sql.lstrip().upper().startswith(("SELECT", "WITH"))
            for row in db.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            if row["detail"].startswith("SCAN")
        }
        assert not {scan for scan in scans if "plan_nodes" in scan or scan.split()[1] in {"n", "node"}}, scans
