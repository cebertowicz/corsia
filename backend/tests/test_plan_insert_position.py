"""An insert and a split land beside the task they name, whatever has settled above it.

Settled siblings keep their stored order keys and open ones are not renumbered, so
a sibling's stored key is not its position once one above it has settled
(``plans.node_order.open_position``).
"""

from __future__ import annotations

import itertools

import pytest

from plans import node_order, service
from tests.plan_close_next_helpers import close, owner_plan, plan_update, revision, row, select, task
from tests.test_plan_reconcile_release import db  # noqa: F401 - fixture


def _open_top(db, plan_id: str) -> list[str]:
    return [
        str(node["title"]) for node, _path in node_order.open_nodes_with_paths(db, plan_id)
        if node["parent_id"] is None
    ]


def _plan_with_settled(db, settled: int):
    """A plan whose first ``settled`` tasks are closed, with A, B and C open below them."""
    plan = owner_plan(db)
    above = [task(db, plan.id, f"Settled {n}").id for n in range(settled)]
    ids = {title: task(db, plan.id, title).id for title in ("A", "B", "C")}
    for node_id in above:
        plan_update(db, plan.id, "close_node", {
            "node_id": node_id, "expected_revision": revision(db, node_id), "reason": "Not needed",
        })
    assert _open_top(db, plan.id) == ["A", "B", "C"]
    return plan, ids


@pytest.mark.parametrize("settled", [0, 1, 2])
@pytest.mark.parametrize("target, expected", [
    ("A", ["New", "A", "B", "C"]),
    ("B", ["A", "New", "B", "C"]),
    ("C", ["A", "B", "New", "C"]),
])
def test_an_insert_lands_right_before_the_task_it_names(db, settled, target, expected):
    plan, ids = _plan_with_settled(db, settled)

    plan_update(db, plan.id, "insert", {
        "title": "New", "acceptance_criteria": "done", "size": "S", "before_node_id": ids[target],
    })

    assert _open_top(db, plan.id) == expected


@pytest.mark.parametrize("settled", [0, 1, 2])
@pytest.mark.parametrize("source, expected", [
    ("A", ["A", "New", "B", "C"]),
    ("B", ["A", "B", "New", "C"]),
    ("C", ["A", "B", "C", "New"]),
])
def test_a_split_lands_right_after_its_source(db, settled, source, expected):
    plan, ids = _plan_with_settled(db, settled)

    plan_update(db, plan.id, "split", {
        "node_id": ids[source], "expected_revision": revision(db, ids[source]),
        "title": "New", "acceptance_criteria": "done", "size": "S",
    })

    assert _open_top(db, plan.id) == expected


@pytest.fixture
def newest_id_first(monkeypatch):
    """Give each new row a lower id than the last, so which of two tied items leads is fixed."""
    ids = itertools.count(2**64, -1)
    monkeypatch.setattr(service, "_id", lambda: f"{next(ids):032x}")


def _plan_with_tied_keys(db):
    """A plan whose open items are B, P and A, where B and P hold one stored key.

    Phase P folds once its only child is done, so moving B to the top renumbers B and A
    and leaves P its old key; a new child then opens P again beside B.
    """
    plan = owner_plan(db)
    phase = plan_update(db, plan.id, "add", {
        "title": "P", "kind": "phase", "acceptance_criteria": "done",
    })["node"]["id"]
    child = task(db, plan.id, "Child", parent_id=phase).id
    ids = {title: task(db, plan.id, title).id for title in ("A", "B")}
    select(db, plan.id, child)
    close(db, plan.id, "mark_done", child)
    plan_update(db, plan.id, "reorder", {
        "node_id": ids["B"], "expected_revision": revision(db, ids["B"]), "order_key": 0,
    })
    task(db, plan.id, "Next child", parent_id=phase)
    ids["P"] = phase
    assert _open_top(db, plan.id) == ["B", "P", "A"]
    assert row(db, ids["B"])["order_key"] == row(db, phase)["order_key"]
    return plan, ids


@pytest.mark.parametrize("target, expected", [
    ("B", ["New", "B", "P", "A"]),
    ("P", ["B", "New", "P", "A"]),
    ("A", ["B", "P", "New", "A"]),
])
def test_an_insert_beside_a_shared_key_lands_right_before_its_target(
    db, newest_id_first, target, expected,
):
    plan, ids = _plan_with_tied_keys(db)

    plan_update(db, plan.id, "insert", {
        "title": "New", "acceptance_criteria": "done", "size": "S", "before_node_id": ids[target],
    })

    assert _open_top(db, plan.id) == expected


def test_a_split_of_a_task_that_shares_its_key_lands_right_after_it(db, newest_id_first):
    plan, ids = _plan_with_tied_keys(db)

    plan_update(db, plan.id, "split", {
        "node_id": ids["B"], "expected_revision": revision(db, ids["B"]),
        "title": "New", "acceptance_criteria": "done", "size": "S",
    })

    assert _open_top(db, plan.id) == ["B", "New", "P", "A"]
