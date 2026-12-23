"""The Later cut an agent draws under its own tasks.

`later` is one flag on one task: auto-selection skips it, no wake of the owner
counts it (a watch the owner armed still fires), its reason rides the event, and starting the task takes it back. The
status line counts both sides of the cut, and the set-aside expiry wake names it
as the alternative to moving a date again. Every test here drives the real
mutation boundary or the real reader, so a predicate dropped from one place fails.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from plans import later_fields, node_order, projections, service, status_context
from plans.later_fields import LATER_WITHOUT_TASKS, REASON_WITHOUT_LATER
from plans.upkeep_notice import notice_for
from tests.plan_close_next_helpers import (
    OWNER, next_block, owner_plan, pause, plan_update, queue_active, revision, row,
    select, task,
)
from tests.test_plan_reconcile_release import db, seed_threads  # noqa: F401 - fixtures


def _events(db, node_id: str) -> list[dict]:
    """Every `node_later` payload on one node, oldest first."""
    return [
        json.loads(payload) for (payload,) in db.execute(
            "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=?"
            " ORDER BY created_at",
            (node_id, later_fields.EVENT),
        ).fetchall()
    ]


def _later(db, node_id: str) -> int:
    return row(db, node_id)["later"]


def _add(db, plan_id: str, title: str, **params) -> dict:
    return plan_update(
        db, plan_id, "add",
        {"title": title, "acceptance_criteria": f"{title} is verified", "size": "unknown", **params},
    )["node"]


def test_header_progress_counts_only_open_work_above_the_cut(db):
    plan = owner_plan(db)
    above = [task(db, plan.id, f"Now {i}") for i in range(5)]
    for i in range(3):
        _add(db, plan.id, f"Later {i}", later=True)
    select(db, plan.id, above[0].id)

    state = projections.plan_state(plan.id, db=db)
    assert state.progress.open == 8
    assert state.open_above == 5
    from plans import operator_projection
    from plans.boundary import PlanActor

    payload = operator_projection.read_thread("owner", actor=PlanActor(None, "user", None, kind="user"), db=db)
    assert payload["plans"][0]["progress"]["open"] == 8
    assert payload["plans"][0]["progress"]["open_above"] == 5


def test_header_progress_excludes_every_step_of_a_later_phase(db):
    plan = owner_plan(db)
    phase = plan_update(db, plan.id, "add", {
        "kind": "phase", "title": "Later phase", "acceptance_criteria": "Verified",
    })["node"]
    for i in range(2):
        _add(db, plan.id, f"Step {i}", parent_id=phase["id"])
    plan_update(db, plan.id, "edit", {
        "node_id": phase["id"], "later": True, "expected_revision": revision(db, phase["id"]),
    })
    task(db, plan.id, "Now")

    state = projections.plan_state(plan.id, db=db)
    assert state.progress.open == 3
    assert state.open_above == 1


# --- the flag and its refusals ---------------------------------------------


def test_add_below_the_cut_arrives_there_and_says_so_in_its_echo(db):
    plan = owner_plan(db)

    node = _add(db, plan.id, "Someday", later=True)

    assert node["later"] is True
    assert _later(db, node["id"]) == 1
    # Birth is not a crossing: nothing moved across the cut, so no event lies
    # about a reason that was never given.
    assert _events(db, node["id"]) == []


def test_add_above_the_cut_is_the_default(db):
    plan = owner_plan(db)

    assert _add(db, plan.id, "Now")["later"] is False


def test_insert_below_the_cut_keeps_its_position_and_its_flag(db):
    plan = owner_plan(db)
    first = task(db, plan.id, "First")

    node = plan_update(db, plan.id, "insert", {
        "title": "Someday", "acceptance_criteria": "Verified", "size": "unknown",
        "later": True, "before_node_id": first.id,
    })["node"]

    assert node["later"] is True
    assert _later(db, node["id"]) == 1


def test_add_cannot_put_a_new_branch_below_the_cut(db):
    plan = owner_plan(db)

    with pytest.raises(service.PlanInputError) as refused:
        plan_update(db, plan.id, "add", {
            "kind": "phase", "title": "Later branch", "acceptance_criteria": "Verified",
            "later": True,
        })

    assert str(refused.value) == LATER_WITHOUT_TASKS


def test_edit_cannot_put_an_empty_branch_below_the_cut(db):
    plan = owner_plan(db)
    phase = plan_update(db, plan.id, "add", {
        "kind": "phase", "title": "Branch", "acceptance_criteria": "Verified",
    })["node"]

    with pytest.raises(service.PlanInputError) as refused:
        plan_update(db, plan.id, "edit", {
            "node_id": phase["id"], "later": True, "reason": "Not this week",
            "expected_revision": phase["revision"],
        })

    assert str(refused.value) == LATER_WITHOUT_TASKS


def test_a_reason_without_the_cut_is_refused(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")

    with pytest.raises(service.PlanInputError) as refused:
        plan_update(db, plan.id, "edit", {
            "node_id": brief.id, "reason": "Not this week",
            "expected_revision": revision(db, brief.id),
        })

    assert str(refused.value) == REASON_WITHOUT_LATER


def test_the_cut_takes_only_a_bool(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")

    with pytest.raises(service.PlanInputError):
        plan_update(db, plan.id, "edit", {
            "node_id": brief.id, "later": "yes",
            "expected_revision": revision(db, brief.id),
        })


# --- the crossing and its event --------------------------------------------


def test_edit_writes_the_flag_and_records_the_reason_once(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")
    before = revision(db, brief.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "reason": "Steve's cut: after launch",
        "expected_revision": before,
    })

    assert result["node"]["later"] is True
    assert _later(db, brief.id) == 1
    assert _events(db, brief.id) == [{"later": True, "reason": "Steve's cut: after launch"}]
    # One edit, one revision bump, whatever else it wrote.
    assert revision(db, brief.id) == before + 1


def test_edit_without_a_reason_still_records_the_crossing(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")

    plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "expected_revision": revision(db, brief.id),
    })

    assert _events(db, brief.id) == [{"later": True, "reason": None}]


def test_bringing_a_task_back_above_the_cut_is_a_crossing_too(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief", later=True)

    result = plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": False, "expected_revision": revision(db, brief.id),
    })

    assert result["node"]["later"] is False
    assert _later(db, brief.id) == 0
    assert _events(db, brief.id)[-1] == {"later": False, "reason": None}


def test_asking_for_the_cut_that_is_already_set_changes_nothing(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief", later=True)
    before = revision(db, brief.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "reason": "again",
        "expected_revision": before,
    })

    assert result["node"]["later"] is True
    assert revision(db, brief.id) == before
    assert _events(db, brief.id) == []


def test_the_cut_crosses_alongside_a_restatement_in_one_bump(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")

    plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "acceptance_criteria": "Published and read",
        "later": True, "reason": "After the cut",
        "expected_revision": revision(db, brief.id),
    })

    assert row(db, brief.id)["acceptance_criteria"] == "Published and read"
    assert _later(db, brief.id) == 1
    assert len(_events(db, brief.id)) == 1


def test_parking_the_slot_task_while_restating_it_keeps_it_parked(db):
    plan = owner_plan(db)
    held = task(db, plan.id, "Held work")
    other = task(db, plan.id, "Next thing")
    select(db, plan.id, held.id)
    queue_active(db, other.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": held.id, "acceptance_criteria": "Published and read",
        "later": True, "reason": "After the cut",
        "expected_revision": revision(db, held.id),
    })

    # The requirements change releases the attempt; offering the slot back is
    # auto-selection, so it must not start the task the same edit just parked.
    assert _later(db, held.id) == 1
    assert _events(db, held.id) == [{"later": True, "reason": "After the cut"}]
    assert next_block(result)["selected"]["id"] == other.id
    assert (db.execute(
        "SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=? AND released_at IS NULL",
        (held.id,),
    ).fetchone()[0]) == 0


def test_restating_parked_work_does_not_start_it(db):
    plan = owner_plan(db)
    later = task(db, plan.id, "Someday", later=True)
    queue_active(db, later.id)

    plan_update(db, plan.id, "edit", {
        "node_id": later.id, "acceptance_criteria": "Published and read",
        "expected_revision": revision(db, later.id),
    })

    assert _later(db, later.id) == 1
    assert (db.execute(
        "SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=? AND released_at IS NULL",
        (later.id,),
    ).fetchone()[0]) == 0


# --- starting takes it out of Later ----------------------------------------


def test_starting_a_later_task_clears_the_cut_and_says_why(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief", later=True)

    select(db, plan.id, brief.id)

    assert _later(db, brief.id) == 0
    assert _events(db, brief.id) == [{"later": False, "reason": "started"}]


def test_auto_selection_skips_later_work_and_starts_the_task_above_the_cut(db):
    from plans import admission, selection_validity

    plan = owner_plan(db)
    ready = task(db, plan.id, "Do it now")
    later = task(db, plan.id, "Someday", later=True)
    queue_active(db, ready.id)
    queue_active(db, later.id)

    # The candidate cursor every auto-selecting reader walks.
    assert list(node_order.active_task_ids(db, plan.id)) == [ready.id]
    assert selection_validity.first_eligible_active_id(
        db, service._plan_row(db, plan.id),
    ) == ready.id

    admission.reconcile_plan(plan.id, actor_id="owner", provenance="test", db=db)
    db.commit()

    holder = db.execute(
        "SELECT node_id FROM plan_node_attempts WHERE plan_id=? AND released_at IS NULL",
        (plan.id,),
    ).fetchone()
    assert str(holder["node_id"]) == ready.id
    assert _later(db, later.id) == 1


def test_an_explicit_start_of_later_work_still_works(db):
    plan = owner_plan(db)
    first = task(db, plan.id, "Held work")
    later = task(db, plan.id, "Someday", later=True)
    select(db, plan.id, first.id)

    # The cursor hides it from auto-selection only: the agent can still name it.
    assert later.id not in node_order.active_task_ids(db, plan.id)
    assert service.get_node(later.id, db=db).later is True


# --- the slot ---------------------------------------------------------------


def test_moving_the_slot_task_below_the_cut_frees_the_slot_and_reports_next(db):
    plan = owner_plan(db)
    held = task(db, plan.id, "Held work")
    other = task(db, plan.id, "Next thing")
    select(db, plan.id, held.id)
    queue_active(db, other.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": held.id, "later": True, "reason": "After the cut",
        "expected_revision": revision(db, held.id),
    })

    assert _later(db, held.id) == 1
    assert next_block(result)["selected"]["id"] == other.id
    # The parked task stays open: it is counted in Later, not left out as if closed.
    assert next_block(result)["open_tasks_listed"].endswith(" · 1 in Later")
    assert (db.execute(
        "SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=? AND released_at IS NULL",
        (held.id,),
    ).fetchone()[0]) == 0


def test_parking_the_only_task_counts_it_in_later(db):
    from tests.plan_close_next_helpers import listed

    plan = owner_plan(db)
    held = task(db, plan.id, "Held work")
    select(db, plan.id, held.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": held.id, "later": True, "expected_revision": revision(db, held.id),
    })

    assert next_block(result)["open_tasks_listed"] == f"{listed(0, 0)} · 1 in Later"


def test_a_later_flip_on_a_task_that_holds_no_slot_reports_no_next(db):
    plan = owner_plan(db)
    first = task(db, plan.id, "Held work")
    second = task(db, plan.id, "Queued work")
    select(db, plan.id, first.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": second.id, "later": True, "expected_revision": revision(db, second.id),
    })

    assert "next" not in result


def test_bringing_a_task_back_does_not_touch_any_slot(db):
    plan = owner_plan(db)
    held = task(db, plan.id, "Held work")
    later = task(db, plan.id, "Someday", later=True)
    attempt = select(db, plan.id, held.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": later.id, "later": False, "expected_revision": revision(db, later.id),
    })

    assert "next" not in result
    assert (db.execute(
        "SELECT COUNT(*) FROM plan_node_attempts WHERE id=? AND released_at IS NULL",
        (attempt,),
    ).fetchone()[0]) == 1


# --- wakes and nudges -------------------------------------------------------


def test_a_later_task_is_never_actionable_leaf_work(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")
    assert projections.liveness_signal("owner", db=db).count == 1

    plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "expected_revision": revision(db, brief.id),
    })
    db.commit()

    # Without the exclusion an unheld Later task reads `ready` and wakes its
    # owner on the 180-second liveness cadence.
    assert projections.liveness_signal("owner", db=db).count == 0


def test_the_idle_listing_lists_only_above_cut_work_then_counts_the_pile(db):
    from tests.plan_close_next_helpers import close, idle_listed, row_ids

    plan = owner_plan(db)
    active = task(db, plan.id, "In the slot")
    held = task(db, plan.id, "Waiting on legal")
    later = task(db, plan.id, "Someday", later=True)
    select(db, plan.id, active.id)
    queue_active(db, held.id)
    pause(db, plan.id, held.id)
    db.commit()

    result = close(db, plan.id, "mark_done", active.id)

    block = next_block(result)
    assert row_ids(block) == [held.id]
    assert later.id not in row_ids(block)
    assert block["open_tasks_listed"] == f"{idle_listed(1, 1)} · 1 in Later"


def test_a_busy_executors_listing_leaves_later_work_out_and_counts_it(db):
    from tests.plan_close_next_helpers import close, listed, row_ids

    plan = owner_plan(db)
    active = task(db, plan.id, "In the slot")
    following = task(db, plan.id, "Ready next")
    waiting = task(db, plan.id, "Waiting on legal")
    later = task(db, plan.id, "Someday", later=True)
    select(db, plan.id, active.id)
    queue_active(db, following.id)
    queue_active(db, waiting.id)
    pause(db, plan.id, waiting.id)
    db.commit()

    block = next_block(close(db, plan.id, "mark_done", active.id))

    assert block["selected"]["id"] == following.id
    assert row_ids(block) == [waiting.id]
    assert block["open_tasks_listed"] == f"{listed(1, 1)} · 1 in Later"


def test_when_only_later_work_is_left_the_listing_only_counts_it(db):
    from tests.plan_close_next_helpers import close, listed, row_ids

    plan = owner_plan(db)
    active = task(db, plan.id, "In the slot")
    later = task(db, plan.id, "Someday", later=True)
    select(db, plan.id, active.id)
    db.commit()

    block = next_block(close(db, plan.id, "mark_done", active.id))

    assert later.id not in row_ids(block)
    assert block["open_tasks_listed"] == f"{listed(0, 0)} · 1 in Later"


@pytest.mark.parametrize("parked", ["ready", "blocked"])
def test_a_parked_leaf_does_not_hide_that_the_rest_needs_the_person(parked):
    from plans import operator_node_state, operator_plan_display
    from tests.test_plan_not_moving import _leaf

    agent_hold = {"placed": True, "kind": "blocked", "owner_kind": "thread", "owner_id": "agent"}
    causes = (agent_hold,) if parked == "blocked" else ()
    nodes = [_leaf("theirs", "review", review="human_review"), _leaf("someday", parked, *causes)]
    counts = dict.fromkeys(operator_node_state.DISTRIBUTION_KEYS, 0)
    for node in nodes:
        counts[operator_node_state.leaf_bucket(node)] += 1

    display = operator_plan_display.plan_display(
        {"state": "active"}, counts, nodes, frozenset(), frozenset({"someday"}),
    )

    assert display["not_moving"]["need_you"] == 1


def test_the_status_line_counts_both_sides_of_the_cut(db):
    plan = owner_plan(db)
    task(db, plan.id, "Do it now")
    task(db, plan.id, "Someday", later=True)

    thin = status_context.projection(db, service._plan_row(db, plan.id), actor=OWNER)

    assert thin["progress"]["above_cut"] == 1
    assert thin["progress"]["later"] == 1


def test_the_status_never_offers_later_work_as_the_next_step(db):
    plan = owner_plan(db)
    later = task(db, plan.id, "Someday", later=True)
    following = task(db, plan.id, "Ready next")
    db.commit()

    thin = status_context.projection(db, service._plan_row(db, plan.id), actor=OWNER)

    # The Later task ranks first, so without the cut it would be offered here.
    assert thin["next_step"]["id"] == following.id
    assert later.id != thin["next_step"]["id"]


def test_the_status_counts_move_when_the_cut_moves(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")

    plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "expected_revision": revision(db, brief.id),
    })

    thin = status_context.projection(db, service._plan_row(db, plan.id), actor=OWNER)

    assert (thin["progress"]["above_cut"], thin["progress"]["later"]) == (0, 1)


def test_work_the_agent_scheduled_is_only_said_when_it_is_above_the_cut(db):
    plan = owner_plan(db)
    brief = task(db, plan.id, "Draft the brief")
    due = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    plan_update(db, plan.id, "arm_watch", {
        "node_id": brief.id, "condition": {"type": "deadline", "value": due},
        "reason": "Review after the partner reads it",
        "expected_revision": revision(db, brief.id),
    })
    plan_row = service._plan_row(db, plan.id)

    said = status_context.projection(db, plan_row, actor=OWNER).get("note", "")
    assert "You scheduled 1 of these yourself" in said

    plan_update(db, plan.id, "edit", {
        "node_id": brief.id, "later": True, "expected_revision": revision(db, brief.id),
    })

    quiet = status_context.projection(db, plan_row, actor=OWNER)
    assert "You scheduled" not in quiet.get("note", "")


def test_the_upkeep_line_names_the_task_above_the_cut_and_stays_quiet_about_later(db):
    plan = owner_plan(db)
    later = task(db, plan.id, "Someday", later=True)
    ready = task(db, plan.id, "Do it now")

    line = notice_for(db, "owner", "bash")

    assert ready.id in line and later.id not in line


def test_the_upkeep_line_counts_the_later_pile_when_it_is_all_that_is_left(db):
    plan = owner_plan(db)
    task(db, plan.id, "Someday", later=True)
    task(db, plan.id, "Someday too", later=True)

    line = notice_for(db, "owner", "bash")

    assert line.endswith("plan_update add, then start it. · 2 in Later")


def test_the_upkeep_line_says_nothing_about_an_empty_pile(db):
    owner_plan(db)

    assert notice_for(db, "owner", "bash").endswith("plan_update add, then start it.")


def test_the_pane_reads_which_rows_sit_below_the_cut(db):
    """The sheet's Later row reads ``later`` off each operator node; the server is its one source."""
    from plans import operator_projection
    from tests.plan_close_next_helpers import HUMAN

    plan = owner_plan(db)
    now = task(db, plan.id, "Do it now")
    someday = task(db, plan.id, "Someday", later=True)

    nodes = {
        node["id"]: node
        for node in operator_projection.read_thread("owner", actor=HUMAN, db=db)["plans"][0]["nodes"]
    }

    assert nodes[someday.id]["later"] is True
    assert nodes[now.id]["later"] is False


def test_a_later_row_carries_the_reason_of_its_latest_crossing(db):
    """The row shows why a task is in Later: the reason its latest move recorded, never an older one."""
    plan = owner_plan(db)
    now = task(db, plan.id, "Do it now")
    brief = task(db, plan.id, "Draft the brief")
    for later, reason in ((True, "First reason"), (False, None), (True, "Steve's cut: after launch")):
        plan_update(db, plan.id, "edit", {
            "node_id": brief.id, "later": later, "expected_revision": revision(db, brief.id),
            **({"reason": reason} if reason else {}),
        })

    nodes = _pane_nodes(db)

    assert nodes[brief.id]["later_reason"] == "Steve's cut: after launch"
    assert nodes[now.id]["later_reason"] is None


def _phase(db, plan_id: str, title: str, *, parent_id: str | None = None):
    node = service.add_node(
        plan_id, kind="phase", title=title, acceptance_criteria=f"{title} is verified",
        parent_id=parent_id, db=db,
    )
    db.commit()
    return node


def _pane_nodes(db) -> dict[str, dict]:
    from plans import operator_projection
    from tests.plan_close_next_helpers import HUMAN

    return {
        node["id"]: node
        for node in operator_projection.read_thread("owner", actor=HUMAN, db=db)["plans"][0]["nodes"]
    }


def test_a_phase_whose_open_tasks_are_all_later_reads_later(db):
    """A branch carries no stored flag; the pane rolls it up so the sheet folds it into Later."""
    plan = owner_plan(db)
    phase = _phase(db, plan.id, "Launch follow-ups")
    task(db, plan.id, "Write the recap", parent_id=phase.id)
    task(db, plan.id, "Archive the drafts", parent_id=phase.id)
    finished = task(db, plan.id, "Send the notes", parent_id=phase.id)
    plan_update(db, plan.id, "mark_done", {
        "node_id": finished.id, "expected_revision": revision(db, finished.id), "evidence": "Sent",
    })
    _item_to_later(db, plan.id, phase)

    assert _pane_nodes(db)[phase.id]["later"] is True


# --- a top-level item is in Later whole or not at all (the person, Nov 24) ---


def _item(db, plan_id: str, title: str = "Launch") -> tuple:
    phase = _phase(db, plan_id, title)
    steps = [task(db, plan_id, name, parent_id=phase.id) for name in ("Draft", "Review", "Ship")]
    return phase, steps


def _item_to_later(db, plan_id: str, phase) -> None:
    plan_update(db, plan_id, "edit", {
        "node_id": phase.id, "expected_revision": revision(db, phase.id), "later": True,
    })


def test_editing_one_step_moves_its_whole_item_and_writes_no_branch_flag(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)

    plan_update(db, plan.id, "edit", {
        "node_id": steps[1].id, "expected_revision": revision(db, steps[1].id),
        "later": True, "reason": "After launch",
    })

    assert [_later(db, step.id) for step in steps] == [1, 1, 1]
    assert _later(db, phase.id) == 0
    assert _pane_nodes(db)[phase.id]["later"] is True
    # Every step that crossed says why, with the reason given once.
    assert [_events(db, step.id) for step in steps] == [[{"later": True, "reason": "After launch"}]] * 3


def test_editing_the_branch_moves_its_whole_item(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)

    _item_to_later(db, plan.id, phase)

    assert [_later(db, step.id) for step in steps] == [1, 1, 1]


def test_pulling_back_one_step_brings_back_the_whole_item(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    _item_to_later(db, plan.id, phase)

    plan_update(db, plan.id, "edit", {
        "node_id": steps[2].id, "expected_revision": revision(db, steps[2].id), "later": False,
    })

    assert [_later(db, step.id) for step in steps] == [0, 0, 0]
    assert _pane_nodes(db)[phase.id]["later"] is False


#: What an edit with `later` gets when the rest of its item moved with it, word for
#: word. Restated here rather than read from `prompts.plan_top`, so a change to the
#: sentence fails a test instead of moving the assertion with it.
_TAIL = (
    "the other open tasks of '{item}'. Later takes or releases a whole item: an edit"
    " with later true or false on any one of its tasks moves all of them. To move one"
    " task alone, first edit it with parent_id null so it becomes an item of its own."
)


def test_an_edit_that_moves_an_item_names_the_tasks_that_moved_with_it(db):
    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id),
        "later": True, "reason": "After launch",
    })

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Review'; 'Ship', " + _TAIL.format(item="Launch")
    )
    assert [_later(db, step.id) for step in steps] == [1, 1, 1]


def test_pulling_an_item_back_names_the_tasks_it_brought_with_it(db):
    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)
    _item_to_later(db, plan.id, steps[0])

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[1].id, "expected_revision": revision(db, steps[1].id), "later": False,
    })

    assert result["moved_with_it"] == (
        "Also moved out of Later with it: 'Draft'; 'Ship', " + _TAIL.format(item="Launch")
    )
    assert [_later(db, step.id) for step in steps] == [0, 0, 0]


def test_a_pull_back_that_makes_room_still_names_the_items_it_moved(db):
    """The new key rides along the pull back's own `landing`; neither replaces the other."""
    from plans import plan_cap

    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)
    _item_to_later(db, plan.id, steps[0])
    for index in range(plan_cap.CAP + 1):
        task(db, plan.id, f"Waiting {index}")

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id), "later": False,
    })

    assert result["landing"] == (
        f"To keep {plan_cap.CAP} items waiting to start,"
        # The cap moves the bottom of plan order first, and the pulled-back item stays.
        " this moved to Later: 'Waiting 5'; 'Waiting 4'."
    )
    assert result["moved_with_it"].startswith("Also moved out of Later with it: 'Review'; 'Ship'")


def test_an_edit_with_nothing_to_move_with_it_names_nothing(db):
    plan = owner_plan(db)
    alone = task(db, plan.id, "Alone")
    _phase, steps = _item(db, plan.id)
    _item_to_later(db, plan.id, steps[0])

    for node_id in (alone.id, steps[0].id):
        result = plan_update(db, plan.id, "edit", {
            "node_id": node_id, "expected_revision": revision(db, node_id), "later": True,
        })
        assert "moved_with_it" not in result


def test_an_edit_on_a_phase_names_the_tasks_outside_it_and_not_its_own(db):
    """The phase's own tasks are the work the agent named, so they are not moved with it."""
    plan = owner_plan(db)
    launch = _phase(db, plan.id, "Launch")
    task(db, plan.id, "Wrap up", parent_id=launch.id)
    build = _phase(db, plan.id, "Build", parent_id=launch.id)
    task(db, plan.id, "Write the code", parent_id=build.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": build.id, "expected_revision": revision(db, build.id), "later": True,
    })

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Wrap up', " + _TAIL.format(item="Launch")
    )


def _raised_decision(db, plan_id: str, phase) -> dict:
    """A decision raised to the person from a task of ``phase``; its node sits in the item."""
    from plans import decisions

    source = task(db, plan_id, "Name the feature", parent_id=phase.id)
    common = {"actor": OWNER, "provenance": "test.later", "db": db}
    drafted = decisions.draft(
        plan_id, source_node_id=source.id, mutation_id="decision-draft",
        title="Which name?", context="Two names fit.", tradeoff="One is shorter.",
        recommendation="A", rationale="Clarity wins.", other_enabled=True,
        options=[{"id": "A", "label": "Plans"}, {"id": "B", "label": "Structured plans"}],
        **common,
    ).result["decision"]
    reviewed = decisions.parent_review(
        drafted["id"], expected_revision=drafted["revision"], mutation_id="decision-review", **common,
    ).result["decision"]
    decisions.raise_to_user(
        reviewed["id"], expected_revision=reviewed["revision"], mutation_id="decision-raise", **common,
    )
    db.commit()
    return reviewed


@pytest.mark.parametrize("decision_first", [True, False])
def test_a_refused_decision_a_bulk_later_moved_anyway_is_named(db, decision_first):
    """A named node whose own edit is refused still moves when another named task's write
    flips its item; the answer names it, because its refusal is all the agent would see."""
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    decision = _raised_decision(db, plan.id, phase)["node_id"]
    named = [decision, steps[0].id] if decision_first else [steps[0].id, decision]

    result = plan_update(db, plan.id, "edit", {"node_ids": named, "later": True})

    assert [entry["node_id"] for entry in result["refused"]] == [decision]
    assert _later(db, decision) == 1
    assert "'Which name?'" in result["moved_with_it"]


def test_a_raised_decision_under_the_item_is_named_when_it_moves(db):
    """A decision the agent raised for the person sits under its source's parent, so it moves with the item."""
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    reviewed = _raised_decision(db, plan.id, phase)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id), "later": True,
    })

    assert "'Which name?'" in result["moved_with_it"]
    assert _later(db, reviewed["node_id"]) == 1


def test_a_bulk_later_names_only_the_task_it_did_not_name(db):
    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)

    result = plan_update(db, plan.id, "edit", {
        "node_ids": [steps[0].id, steps[1].id], "later": True,
    })

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Ship', " + _TAIL.format(item="Launch")
    )
    assert [_later(db, step.id) for step in steps] == [1, 1, 1]


def test_a_refused_id_in_a_bulk_later_names_nothing(db):
    """The read runs before each node's own write, so a write the savepoint took back says nothing."""
    from plans import mutations, service

    plan = owner_plan(db)
    launch = _phase(db, plan.id, "Launch")
    draft = task(db, plan.id, "Draft", parent_id=launch.id)
    task(db, plan.id, "Recap", parent_id=launch.id)
    wrap = _phase(db, plan.id, "Wrap")
    archive = task(db, plan.id, "Archive", parent_id=wrap.id)
    # A live helper on `draft` refuses its own move, after the read already ran.
    child_plan = service.ensure_plan("thread", "worker", db=db)
    mutations.attach_spawned_thread(draft.id, "worker", actor_id="root", db=db)
    service.add_node(child_plan.id, kind="task", title="Child work", acceptance_criteria="Done", db=db)
    db.commit()

    result = plan_update(db, plan.id, "edit", {"node_ids": [draft.id, archive.id], "later": True})

    assert [entry["node_id"] for entry in result["changed"]] == [archive.id]
    assert [entry["node_id"] for entry in result["refused"]] == [draft.id]
    assert "moved_with_it" not in result


def test_a_bulk_later_over_two_items_names_each_items_own_tasks(db):
    """One sentence per item, joined by a space: an item's tasks move with their own item only."""
    plan = owner_plan(db)
    launch = _phase(db, plan.id, "Launch")
    draft = task(db, plan.id, "Draft", parent_id=launch.id)
    task(db, plan.id, "Review", parent_id=launch.id)
    wrap = _phase(db, plan.id, "Wrap")
    archive = task(db, plan.id, "Archive", parent_id=wrap.id)
    task(db, plan.id, "Send the notes", parent_id=wrap.id)

    result = plan_update(db, plan.id, "edit", {"node_ids": [draft.id, archive.id], "later": True})

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Review', " + _TAIL.format(item="Launch") + " "
        + "Also moved to Later with it: 'Send the notes', " + _TAIL.format(item="Wrap")
    )


def test_an_edit_that_moves_a_task_out_of_its_item_names_nothing(db):
    """Promoting a task makes it its own item, so no task of the item it left moves with it."""
    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id),
        "parent_id": None, "later": True,
    })

    assert "moved_with_it" not in result
    assert row(db, steps[0].id)["parent_id"] is None
    assert [_later(db, step.id) for step in steps] == [1, 0, 0]


def test_an_edit_that_moves_a_task_into_an_item_names_that_items_tasks(db):
    """The node is placed first and the item it lands in flips after, so the old item is not what moves."""
    plan = owner_plan(db)
    launch, steps = _item(db, plan.id)
    wrap = _phase(db, plan.id, "Wrap")
    sent = task(db, plan.id, "Send the notes", parent_id=wrap.id)
    archived = task(db, plan.id, "Archive the drafts", parent_id=wrap.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id),
        "parent_id": wrap.id, "later": True,
    })

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Send the notes'; 'Archive the drafts', "
        + _TAIL.format(item="Wrap")
    )
    assert [_later(db, step.id) for step in steps] == [1, 0, 0]
    assert [_later(db, node.id) for node in (sent, archived)] == [1, 1]
    assert row(db, steps[0].id)["parent_id"] == wrap.id


def test_a_bulk_later_lists_two_tasks_that_share_a_title_once_each(db):
    """The tasks are told apart by id: two of one item may carry the same title."""
    plan = owner_plan(db)
    launch = _phase(db, plan.id, "Launch")
    first = task(db, plan.id, "Draft", parent_id=launch.id)
    second = task(db, plan.id, "Draft", parent_id=launch.id)
    task(db, plan.id, "Review", parent_id=launch.id)
    task(db, plan.id, "Review", parent_id=launch.id)

    result = plan_update(db, plan.id, "edit", {"node_ids": [first.id, second.id], "later": True})

    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Review'; 'Review', " + _TAIL.format(item="Launch")
    )


def test_a_park_that_moves_an_item_names_what_moved_with_it(db):
    plan = owner_plan(db)
    _phase, steps = _item(db, plan.id)
    other = task(db, plan.id, "Next thing")
    select(db, plan.id, steps[0].id)
    queue_active(db, other.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[0].id, "later": True, "expected_revision": revision(db, steps[0].id),
    })

    assert next_block(result)["selected"]["id"] == other.id
    assert result["moved_with_it"] == (
        "Also moved to Later with it: 'Review'; 'Ship', " + _TAIL.format(item="Launch")
    )


def test_a_step_added_to_an_item_in_later_is_born_there(db):
    plan = owner_plan(db)
    phase, _steps = _item(db, plan.id)
    _item_to_later(db, plan.id, phase)

    added = _add(db, plan.id, "Follow up", parent_id=phase.id)

    assert added["later"] is True
    assert _pane_nodes(db)[phase.id]["later"] is True


def test_a_step_naming_the_other_side_from_its_item_is_refused(db):
    plan = owner_plan(db)
    phase, _steps = _item(db, plan.id)

    with pytest.raises(service.PlanInputError) as refused:
        _add(db, plan.id, "Someday", parent_id=phase.id, later=True)

    assert str(refused.value) == later_fields.LATER_NOT_ITEM.format(title="Launch", side="not in Later")


def test_starting_a_step_of_an_item_in_later_brings_the_whole_item_back(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    _item_to_later(db, plan.id, phase)

    plan_update(db, plan.id, "start", {
        "node_id": steps[0].id, "expected_revision": revision(db, steps[0].id),
    })

    assert [_later(db, step.id) for step in steps] == [0, 0, 0]


def test_a_task_moved_into_an_item_takes_its_side(db):
    plan = owner_plan(db)
    phase, _steps = _item(db, plan.id)
    _item_to_later(db, plan.id, phase)
    loose = task(db, plan.id, "Loose end")

    plan_update(db, plan.id, "edit", {
        "node_id": loose.id, "expected_revision": revision(db, loose.id), "parent_id": phase.id,
    })

    assert _later(db, loose.id) == 1
    assert _pane_nodes(db)[phase.id]["later"] is True


def _open_attempts(db, node_id: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM plan_node_attempts WHERE node_id=? AND released_at IS NULL", (node_id,),
    ).fetchone()[0]


def test_moving_an_item_frees_the_slot_another_of_its_steps_holds(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    other = task(db, plan.id, "Next thing")
    select(db, plan.id, steps[0].id)
    queue_active(db, other.id)

    result = plan_update(db, plan.id, "edit", {
        "node_id": steps[2].id, "later": True, "expected_revision": revision(db, steps[2].id),
    })

    assert _open_attempts(db, steps[0].id) == 0
    assert next_block(result)["selected"]["id"] == other.id


def test_a_bulk_later_frees_the_slot_another_step_of_the_item_holds(db):
    plan = owner_plan(db)
    phase, steps = _item(db, plan.id)
    select(db, plan.id, steps[0].id)

    result = plan_update(db, plan.id, "edit", {"node_ids": [phase.id], "later": True})

    assert [entry["node_id"] for entry in result["changed"]] == [phase.id]
    assert [_later(db, step.id) for step in steps] == [1, 1, 1]
    assert _open_attempts(db, steps[0].id) == 0


def test_the_first_start_brings_back_an_item_only_partly_in_later(db):
    from plans import plan_cap

    plan = owner_plan(db)
    _phase_row, steps = _item(db, plan.id)
    # Written before the whole-item rule: one step in Later, two not.
    db.execute("UPDATE plan_nodes SET later=1 WHERE id=?", (steps[0].id,))

    assert plan_cap.whole_items(db, plan.id) == 1
    assert [_later(db, step.id) for step in steps] == [0, 0, 0]
    assert plan_cap.whole_items(db, plan.id) == 0


def test_a_phase_with_nothing_open_is_not_later(db):
    plan = owner_plan(db)
    phase = _phase(db, plan.id, "Done phase")
    finished = task(db, plan.id, "Only task", parent_id=phase.id)
    plan_update(db, plan.id, "mark_done", {
        "node_id": finished.id, "expected_revision": revision(db, finished.id), "evidence": "Done",
    })

    assert _pane_nodes(db)[phase.id]["later"] is False
