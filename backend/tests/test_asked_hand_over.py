"""A hand-over carries the goal and done-when list of the whole piece of work.

Whichever plan or workflow step a task is handed from, its worker reads the same
piece: the plain phase the outermost run sits under, found across the plans the
work was handed through. The run's own goal comes along where it says something
else. Both go whole or as one line naming their reads, never trimmed.
"""

from __future__ import annotations

import json
import logging

import pytest

from plans import service
from tests.asked_helpers import (
    DONE, GOAL, PUBLIC, RUN_GOAL, STEPS, asked_lines, attach, helper_text, message, piece, plain_line,
    reviewer_head, reviewer_text, run, run_lines, seeded, task,
)
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_outdated_hand_over import sent, written

__all__ = ["db"]

BOUND = 16384
CUT = (
    "What was asked and Done when are too long to include here. plan_read(thread_id='{thread}', node_id='{node}') "
    "returns them. Read them before you continue; if you can't, say so in your result."
)
RUN_CUT = " plan_read(thread_id='{thread}', node_id='{node}') returns the workflow's own goal."


# --- which piece ---


def test_a_plain_task_is_its_own_piece_and_has_no_whole_piece_line(db):
    node_id = task(db, title="Sunday opening", intent=GOAL)
    node = service.get_node(node_id, db=db)

    asked = asked_lines(node, done="Sunday opening: done")
    assert message(db, node_id) == helper_text(node_id, "Sunday opening", asked, whole=None)


def test_a_workflow_step_carries_the_piece_and_the_runs_own_goal(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)

    assert message(db, steps["Estimate"]) == helper_text(
        steps["Estimate"], "Estimate", asked_lines(whole) + run_lines(), whole="Sunday opening",
    )


def test_a_step_of_a_run_inside_a_run_climbs_to_the_outermost(db):
    whole = piece(db)
    nested = [{"id": "part", "title": "Part", "workflow": "inner", "version": "v1", "difficulty": "routine",
               "steps": STEPS}]
    _phase, steps = run(db, parent=whole, steps=nested)

    assert asked_lines(whole) + run_lines() in message(db, steps["Estimate"])


def test_a_run_with_no_plain_parent_is_the_piece_and_not_a_second_goal(db):
    phase, steps = run(db)

    text = message(db, steps["Estimate"])
    assert asked_lines(phase, goal=RUN_GOAL, done="The run is done") in text
    assert 'whole piece of work, "Estimate run"' in text
    assert "The workflow's own goal" not in text


def test_two_runs_under_one_piece_share_it_and_keep_their_own_goals(db):
    whole = piece(db)
    _one, first = run(db, parent=whole, goal="First run's goal.")
    _two, second = run(db, parent=whole, goal="Second run's goal.")

    assert asked_lines(whole) + run_lines("First run's goal.") in message(db, first["Estimate"])
    assert asked_lines(whole) + run_lines("Second run's goal.") in message(db, second["Estimate"])


def test_a_sub_task_under_a_step_belongs_to_the_steps_piece(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    child = task(db, parent_id=steps["Estimate"])

    assert message(db, child) == helper_text(
        child, "Count the tills", asked_lines(whole) + run_lines(), whole="Sunday opening",
    )


def test_a_helpers_own_helper_gets_the_same_piece(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")

    assert message(db, own, sender="helper") == helper_text(
        own, "Count the tills", asked_lines(whole) + run_lines(), whole="Sunday opening", sender="helper",
    )


def test_a_piece_with_no_goal_of_its_own_sends_the_one_it_inherits(db):
    source = piece(db)
    plan = service.ensure_plan("thread", AUTHOR, db=db)
    node = service.add_node(
        plan.id, kind="task", title="Part", acceptance_criteria="Part done", intent_node_id=source.id, db=db,
    )
    db.commit()

    assert f"What was asked (revision 1): {GOAL}\nDone when: Part done" in message(db, node.id)


# --- the run's own goal ---


@pytest.mark.parametrize("same", ["text", "inherited"])
def test_the_runs_goal_is_left_out_when_it_says_nothing_else(db, same):
    whole = piece(db)
    _phase, steps = run(
        db, parent=whole, goal=GOAL if same == "text" else None, inherits=whole.id if same == "inherited" else None,
    )

    text = message(db, steps["Estimate"])
    assert asked_lines(whole) in text
    assert "The workflow's own goal" not in text


def _helpers_run(db, *, goal, inherits=None):
    """A step of the author's run handed to a helper, who runs a workflow of its own on it."""
    whole = piece(db)
    outer, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own_piece = piece(db, "helper", title="My part", goal="The helper's part.", done="Part done")
    own_run, own_steps = run(
        db, parent=own_piece, owner="helper", goal=goal, inherits=outer.id if inherits else None,
    )
    return whole, outer, own_run, own_steps


def test_a_helpers_run_with_its_own_goal_shows_that_goal_and_not_the_parents(db):
    whole, _outer, _own, steps = _helpers_run(db, goal="The helper's own run goal.")

    text = message(db, steps["Estimate"], sender="helper")
    assert asked_lines(whole) + run_lines("The helper's own run goal.") in text
    assert RUN_GOAL not in text
    assert "The helper's part." not in text


def test_a_helpers_run_that_inherited_its_goal_shows_the_goal_it_inherited(db):
    whole, _outer, _own, steps = _helpers_run(db, goal=None, inherits=True)

    assert asked_lines(whole) + run_lines() in message(db, steps["Estimate"], sender="helper")


def _too_long(db, whole) -> None:
    db.execute("UPDATE plan_nodes SET acceptance_criteria=? WHERE id=?", ("x" * BOUND, whole.id))
    db.commit()


def test_the_cut_line_names_the_thread_that_owns_each_goal(db):
    whole, outer, own_run, steps = _helpers_run(db, goal="The helper's own run goal.")
    _too_long(db, whole)

    text = message(db, steps["Estimate"], sender="helper")
    assert (CUT + RUN_CUT.replace("{thread}", "{run_thread}").replace("{node}", "{run_node}")).format(
        thread=AUTHOR, node=whole.id, run_thread="helper", run_node=own_run.id,
    ) in text


def test_the_cut_line_of_an_inherited_run_goal_names_the_node_that_holds_it(db):
    whole, outer, _own, steps = _helpers_run(db, goal=None, inherits=True)
    _too_long(db, whole)

    text = message(db, steps["Estimate"], sender="helper")
    assert CUT.format(thread=AUTHOR, node=whole.id) + RUN_CUT.format(thread=AUTHOR, node=outer.id) in text


def test_the_cut_line_of_a_task_in_no_run_names_the_handed_steps_run(db):
    whole = piece(db)
    outer, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")
    _too_long(db, whole)

    text = message(db, own, sender="helper")
    assert CUT.format(thread=AUTHOR, node=whole.id) + RUN_CUT.format(thread=AUTHOR, node=outer.id) in text


# --- whole or cut ---


def _sized(db, *, over: int):
    """A step whose piece makes the block ``over`` bytes past the bound, measured as it is emitted."""
    whole = piece(db)
    phase, steps = run(db, parent=whole)
    emitted = {
        "node_id": whole.id, "title": "Sunday opening", "requirements_revision": 1, "intent": GOAL,
        "acceptance_criteria": "",
        "run_goal": {"node_id": phase.id, "requirements_revision": 1, "intent": RUN_GOAL},
        "how_to_read": (
            "intent and acceptance_criteria are the task's and current: they win where run_goal conflicts. "
            "A condition only in run_goal still applies; name it in your result."
        ),
    }
    done = "x" * (BOUND + over - len(json.dumps(emitted, sort_keys=True)))
    db.execute("UPDATE plan_nodes SET acceptance_criteria=? WHERE id=?", (done, whole.id))
    db.commit()
    return whole, phase, steps, {**emitted, "acceptance_criteria": done}


def test_at_the_bound_the_whole_text_goes(db):
    whole, _phase, steps, emitted = _sized(db, over=0)

    asked = asked_lines(whole, done=emitted["acceptance_criteria"]) + run_lines()
    assert message(db, steps["Estimate"]) == helper_text(
        steps["Estimate"], "Estimate", asked, whole="Sunday opening")
    assert message(db, steps["Review"]) == reviewer_text(steps["Review"], asked)


def test_one_byte_past_the_bound_the_reads_go_instead(db):
    whole, phase, steps, _emitted = _sized(db, over=1)

    asked = CUT.format(thread=AUTHOR, node=whole.id) + RUN_CUT.format(thread=AUTHOR, node=phase.id)
    assert message(db, steps["Estimate"]) == helper_text(
        steps["Estimate"], "Estimate", asked, whole="Sunday opening")
    assert message(db, steps["Review"]) == reviewer_text(steps["Review"], asked)


@pytest.mark.parametrize("over", [0, 1])
def test_the_block_is_whole_or_cut_and_names_a_thread_only_to_another_reader(db, over):
    from plans import asked

    whole, phase, steps, emitted = _sized(db, over=over)
    found = asked.resolve(db, steps["Estimate"])

    told = asked.block(found, reader_thread="helper", max_bytes=BOUND)
    own = asked.block(found, reader_thread=AUTHOR, max_bytes=BOUND)
    if not over:
        assert told == own == emitted
        return
    line = (
        "Too long to include here. plan_read({where}node_id='%s') returns the intent and acceptance criteria. "
        "Read them before you continue; if you can't, say so in your result. "
        "plan_read({where}node_id='%s') returns the workflow's own goal."
    ) % (whole.id, phase.id)
    named = {key: emitted[key] for key in ("node_id", "title", "requirements_revision")}
    assert told == {**named, "cut": line.format(where=f"thread_id='{AUTHOR}', ")}
    assert own == {**named, "cut": line.format(where="")}


# --- a reviewer ---


def test_a_reviewer_reads_the_piece_in_its_brief_and_in_its_own_seeded_task(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)

    asked = asked_lines(whole) + run_lines()
    assert message(db, steps["Review"]) == reviewer_text(steps["Review"], asked)
    attach(db, steps["Review"], "reviewer")
    assert seeded(db, "reviewer") == reviewer_head(asked)


def test_a_seeded_brief_keeps_the_steps_check_and_verdict_when_the_list_is_long(db):
    """The seeded task holds the whole brief in one bound: the list gives way to its read, not the check."""
    whole, phase, steps, _emitted = _sized(db, over=0)

    attach(db, steps["Review"], "reviewer")

    assert seeded(db, "reviewer") == reviewer_head(
        CUT.format(thread=AUTHOR, node=whole.id) + RUN_CUT.format(thread=AUTHOR, node=phase.id))


def test_a_further_send_to_a_reviewer_only_names_its_task(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    sent(db, *written(db, steps["Review"]), "reviewer")

    assert message(db, steps["Review"], worker="reviewer") == f"Go.\n\n{plain_line(steps['Review'], 'Review')}"


# --- failure, fence, scale ---


@pytest.mark.parametrize("title", ["Estimate", "Review"])
def test_a_lookup_that_fails_is_logged_once_and_sends_the_plain_text(db, monkeypatch, caplog, title):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)

    def broken(*_args, **_kwargs):
        raise RuntimeError("lookup broke")

    monkeypatch.setattr("plans.asked.resolve", broken)
    with caplog.at_level(logging.WARNING):
        text = message(db, steps[title])

    if title == "Review":
        assert text == reviewer_text(steps[title], f"What was asked: {RUN_GOAL}")
    else:
        assert text == f"Go.\n\n{plain_line(steps[title], title)}"
    assert [r.getMessage() for r in caplog.records if r.name == "plans.asked"] == [
        f"what was asked could not be read for plan node {steps[title]}"]


def test_a_lookup_that_fails_never_fails_the_attach(db, monkeypatch):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    monkeypatch.setattr("plans.asked.resolve", lambda *_a, **_k: 1 / 0)

    attach(db, steps["Review"], "reviewer")

    assert seeded(db, "reviewer") == reviewer_head(f"What was asked: {RUN_GOAL}")


def test_a_plan_whose_parents_loop_leaves_what_was_asked_out(db, monkeypatch, caplog):
    """The loop is in the rows as read, so only the lookup meets it, not the stored plan's other readers."""
    from plans import asked

    first, second = task(db, title="First"), task(db, title="Second")
    above = {first: second, second: first}
    read = service._node_row
    monkeypatch.setattr(
        service, "_node_row", lambda db, node_id: {**dict(read(db, node_id)), "parent_id": above[node_id]})

    with caplog.at_level(logging.WARNING):
        assert asked.task_line(db, read(db, first), sender=AUTHOR, worker=None) is None
    assert "is above itself" in caplog.text


def test_plans_handed_round_in_a_loop_send_the_plain_text(db, monkeypatch):
    first, second = task(db, title="First"), task(db, title="Second", owner="worker")
    held = {AUTHOR: second, "worker": first}
    monkeypatch.setattr(
        "plans.delegation.handed_task", lambda owner, *, db: service._node_row(db, held[owner]))

    assert message(db, first) == f"Go.\n\n{plain_line(first, 'First')}"


def test_text_from_a_project_the_reader_is_fenced_from_is_withheld(db):
    from infra.project_fence import WITHHELD_LOCAL_ONLY
    from plans import asked

    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-2','Other','t','t')")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-1',1)")
    thread(db, "outsider", project="project-2", spawned_by=None)

    found = asked.resolve(db, steps["Estimate"], reader="outsider")

    assert (found.node_id, found.requirements_revision) == (whole.id, 1)
    assert {found.title, found.intent, found.acceptance_criteria, found.run_goal.intent} == {WITHHELD_LOCAL_ONLY}


def test_no_read_scans_plan_nodes(db):
    """Every statement of the deepest lookup, by its own query plan."""
    from plans import asked

    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper")
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        found = asked.resolve(db, own, worker="next", reader="next")
    finally:
        db.set_trace_callback(None)

    assert found.node_id == whole.id
    reads = [sql for sql in statements if "plan_nodes" in sql]
    assert reads
    scans = {
        row["detail"] for sql in statements for row in db.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
        if row["detail"].startswith("SCAN")
    }
    # The intent chain's own two working tables, one row each; never a stored table.
    assert scans <= {"SCAN chain", "SCAN intent_roots", "SCAN CONSTANT ROW", "SCAN project_inference_policies"}, scans
