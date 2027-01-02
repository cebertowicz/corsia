"""Chat state must not depend on the omitted top-level plan progress."""

from functools import partial
from types import SimpleNamespace

import pytest

from plans import open_rollup, open_titles, open_tree, operator_chat_state, rollup
from tests.plan_close_next_helpers import task
from tests.plan_writer_authorizer import raw_plan_seed
from tests.test_plan_chat_list_state import _activate, _awaiting_user_review, _plan, _states, _thread
from tests.test_plan_reconcile_release import db  # noqa: F401 - fixture


def _with_full_progress(original, *args, **kwargs):
    kwargs["include_progress"] = True
    return original(*args, **kwargs)


def test_omitted_progress_is_not_mistaken_for_computed_state(db):
    thread = _thread(db, "progress-shape")
    plan = _plan(db, thread.thread_id)
    task(db, plan.id, "Open work")
    tree = open_tree.load(db, plan.id)

    lean = open_rollup.rollup_open(db, tree, {}, include_progress=False)
    full = open_rollup.rollup_open(db, tree, {})

    assert type(lean) is rollup.PlanProjection
    assert not hasattr(lean, "progress")
    assert not hasattr(lean, "moving")
    assert not hasattr(lean, "open_above")
    assert isinstance(full, rollup.PlanRollup)
    assert full.progress["open"] > 0


def test_unlisted_title_lookup_queries_all_plans_once(db):
    first = _plan(db, _thread(db, "titles-first").thread_id)
    second = _plan(db, _thread(db, "titles-second").thread_id)
    node = task(db, second.id, "A second plan title")
    trees = [SimpleNamespace(plan={"id": plan.id}, rows=[]) for plan in (first, second)]
    titles = open_titles.PlansTitles(db, trees)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        assert titles[node.id] == "A second plan title"
        assert titles[node.id] == "A second plan title"
        with pytest.raises(KeyError):
            titles["missing"]
        with pytest.raises(KeyError):
            titles["missing"]
    finally:
        db.set_trace_callback(None)
    assert len(statements) == 2


def test_chat_state_matches_full_progress_for_mixed_plans(db, monkeypatch):
    moving = _thread(db, "progress-moving")
    plan = _plan(db, moving.thread_id)
    _activate(db, plan.id, task(db, plan.id, "Active work").id, moving)
    _thread(db, "progress-review")
    _awaiting_user_review(db, _plan(db, "progress-review").id)
    _thread(db, "progress-empty")
    _plan(db, "progress-empty")
    parent = _thread(db, "progress-parent")
    _thread(db, "progress-child")
    parent_plan = _plan(db, parent.thread_id)
    delegated = task(db, parent_plan.id, "Delegate")
    _activate(db, parent_plan.id, delegated.id, parent)
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET spawned_thread_id=? WHERE id=?", ("progress-child", delegated.id))
    child_plan = _plan(db, "progress-child")
    db.execute("UPDATE plans SET parent_plan_id=? WHERE id=?", (parent_plan.id, child_plan.id))
    db.commit()
    _awaiting_user_review(db, child_plan.id)
    ids = ["progress-moving", "progress-review", "progress-empty", "progress-parent"]
    actual = _states(db, ids)

    original = operator_chat_state.open_rollup.rollup_plans
    monkeypatch.setattr(operator_chat_state.open_rollup, "rollup_plans", partial(_with_full_progress, original))
    assert _states(db, ids) == actual
