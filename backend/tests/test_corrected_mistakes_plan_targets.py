"""Where each task a listed point names opens (``api.measurement_corrected_mistakes``)."""
from __future__ import annotations

import json

import pytest

from api.measurement_corrected_mistakes import list_with_plan_targets
from core.measurement_scope import validate_scope
from infra.database import get_db
from plans import service
from plans.delegation import attach_spawned_thread
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_project(connection, "home")
    seed.add_project(connection, "sealed", local_only=True)
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "owner", project="home")
    seed.add_thread(connection, "inside", project="sealed")
    try:
        yield connection
    finally:
        connection.close()


def _task(db, owner: str, title: str = "Write the letter", **more) -> str:
    plan = service.ensure_plan("thread", owner, db=db)
    return service.add_node(plan.id, title=title, acceptance_criteria="Sent", db=db, **{"kind": "task", **more}).id


def _listed(db, *about: dict[str, str], name: str = "sorted") -> dict:
    seed.sort(db, seed.message(db, "m1", "agent"), about=about)
    return list_with_plan_targets(db, PERSON, validate_scope(db, PERSON, "all", None), name, limit=200, offset=0)


def _targets(db, *about: dict[str, str]) -> list:
    (item,) = _listed(db, *about)["items"]
    return [task["plan_target"] for task in item["about"]]


def test_a_task_opens_in_its_own_agents_plan(db):
    task = _task(db, "owner")

    assert _targets(db, {"task_id": task}) == [{"thread_id": "owner", "node_id": task, "step_id": None}]


def test_a_known_step_is_the_row_to_go_to(db):
    run = _task(db, "owner", kind="phase", workflow_ref="letter", workflow_version="v1")
    step = _task(db, "owner", "Draft", parent_id=run, workflow_step="draft", difficulty="routine")

    assert _targets(db, {"task_id": run, "step_id": step}, {"task_id": run, "step_id": "deleted-step"}) == [
        {"thread_id": "owner", "node_id": step, "step_id": None},
        {"thread_id": "owner", "node_id": run, "step_id": None},
    ]


def test_a_subagents_task_opens_under_the_step_that_holds_its_plan(db):
    holder = _task(db, "owner", "Delegated work")
    service.transition_node(holder, "active", db=db)
    seed.add_thread(db, "worker", project="home")
    db.execute("UPDATE threads SET spawned_by='owner' WHERE id='worker'")
    inner = _task(db, "worker")
    assert _targets(db, {"task_id": inner}) == [None], "a plan nothing holds cannot be reached"
    attach_spawned_thread(holder, "worker", actor_id="owner", db=db)

    (item,) = list_with_plan_targets(
        db, PERSON, validate_scope(db, PERSON, "all", None), "sorted", limit=200, offset=0)["items"]
    assert item["about"][0]["plan_target"] == {"thread_id": "owner", "node_id": inner, "step_id": holder}


def test_a_deleted_task_opens_nothing(db):
    assert _targets(db, {"task_id": "deleted-task"}) == [None]


def test_a_local_only_tasks_chat_is_never_named(db):
    hidden = _task(db, "inside", "Private task title")

    reply = _listed(db, {"task_id": hidden})
    assert reply["items"][0]["about"][0]["plan_target"] is None
    assert "inside" not in json.dumps(reply) and "Private task title" not in json.dumps(reply)


def test_rows_that_name_no_task_are_left_as_they_were(db):
    seed.sort(db, seed.message(db, "aside", "agent"), tier="not_correction")
    seed.sort_before_points(db, seed.message(db, "older", "agent"))
    seed.sort(db, seed.message(db, "sealed", "inside"), about=[{"task_id": _task(db, "inside")}])
    seed.message(db, "waits", "agent")
    scope = validate_scope(db, PERSON, "all", None)

    for name in ("waiting", "sorted", "set_aside"):
        assert list_with_plan_targets(db, PERSON, scope, name, limit=200, offset=0) == seed.listed(db, name)
