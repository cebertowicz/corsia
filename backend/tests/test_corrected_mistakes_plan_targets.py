"""Where each task and instruction file a listed point names opens (``api.measurement_corrected_mistakes``)."""
from __future__ import annotations

import json

import pytest

from api.measurement_corrected_mistakes import list_with_openings
from core import correction_points_private
from core.correction_points import correction_list
from core.measurement_scope import validate_scope
from core.thread_family import delete_thread_family
from doceditor.document_scope import scope_bases
from infra.database import get_db, write_transaction
from infra.project_fence import record_local_only_cut
from plans import mutations, service
from plans.delegation import attach_spawned_thread
from registry.path_access import ReadRefused, checked_read
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON
from tests.plan_writer_authorizer import raw_plan_seed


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
    return list_with_openings(db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, name, limit=200, offset=0)


def _targets(db, *about: dict[str, str]) -> list:
    (item,) = _listed(db, *about)["items"]
    return [task["plan_target"] for task in item["about"]]


def _listed_again(db) -> list:
    (item,) = list_with_openings(
        db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, "sorted", limit=200, offset=0)["items"]
    return [task["plan_target"] for task in item["about"]]


def test_a_task_opens_in_its_own_agents_plan(db):
    task = _task(db, "owner")

    assert _targets(db, {"task_id": task}) == [{"thread_id": "owner", "node_id": task, "step_id": None, "step_title": None}]


def test_a_known_step_is_the_row_to_go_to(db):
    run = _task(db, "owner", kind="phase", workflow_ref="letter", workflow_version="v1")
    step = _task(db, "owner", "Draft", parent_id=run, workflow_step="draft", difficulty="routine")

    assert _targets(db, {"task_id": run, "step_id": step}, {"task_id": run, "step_id": "deleted-step"}) == [
        {"thread_id": "owner", "node_id": step, "step_id": None, "step_title": None},
        {"thread_id": "owner", "node_id": run, "step_id": None, "step_title": None},
    ]


def _worker(db, name: str, parent: str) -> None:
    seed.add_thread(db, name, project="home")
    db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (parent, name))


def _handed(db, parent: str, worker: str) -> str:
    """A step of the parent's plan that hands its work to this subagent."""
    step = _task(db, parent, f"Work for {worker}")
    service.transition_node(step, "active", db=db)
    attach_spawned_thread(step, worker, actor_id=parent, db=db)
    return step


def _finish(db, step: str) -> None:
    mutations.request_review(step, evidence="Sent", owner_thread_id="owner", actor_id="owner", db=db)
    service.transition_node(step, "accepted", actor_id="owner", verification_result="passed", verified_by="owner", db=db)


def test_a_subagents_task_opens_under_the_step_that_holds_its_plan(db):
    _worker(db, "worker", "owner")
    inner = _task(db, "worker")
    assert _targets(db, {"task_id": inner}) == [None], "a plan no step holds cannot be reached"
    step = _handed(db, "owner", "worker")

    assert _listed_again(db) == [{"thread_id": "owner", "node_id": inner, "step_id": step, "step_title": "Work for worker"}]


def test_a_finished_step_still_shows_its_subagents_task_until_a_newer_step_does(db):
    _worker(db, "worker", "owner")
    inner = _task(db, "worker")
    first = _handed(db, "owner", "worker")
    _finish(db, first)
    assert _targets(db, {"task_id": inner}) == [{"thread_id": "owner", "node_id": inner, "step_id": first, "step_title": "Work for worker"}]

    second = _handed(db, "owner", "worker")
    assert _listed_again(db) == [{"thread_id": "owner", "node_id": inner, "step_id": second, "step_title": "Work for worker"}]


def test_a_subagents_subagent_opens_in_the_first_chat_that_is_no_subagent(db):
    _worker(db, "worker", "owner")
    _worker(db, "helper", "worker")
    inner = _task(db, "helper")
    step = _handed(db, "owner", "worker")
    _handed(db, "worker", "helper")

    assert _targets(db, {"task_id": inner}) == [{"thread_id": "owner", "node_id": inner, "step_id": step, "step_title": "Work for worker"}]


def test_a_long_chain_of_subagents_still_ends_at_the_first_chat_that_is_none(db):
    chain = ["owner", *(f"worker-{height}" for height in range(12))]
    for parent, worker in zip(chain, chain[1:], strict=False):
        _worker(db, worker, parent)
    inner = _task(db, chain[-1])
    step, *_rest = [_handed(db, parent, worker) for parent, worker in zip(chain, chain[1:], strict=False)]

    assert _targets(db, {"task_id": inner}) == [{"thread_id": "owner", "node_id": inner, "step_id": step, "step_title": "Work for worker-0"}]


def test_subagents_whose_plans_hold_each_other_end_with_no_link(db):
    _worker(db, "worker", "owner")
    _worker(db, "helper", "worker")
    inner = _task(db, "helper")
    into_worker = _handed(db, "owner", "worker")
    _handed(db, "worker", "helper")
    assert _targets(db, {"task_id": inner})[0]["step_id"] == into_worker
    # No operation makes this loop: the worker's plan now hangs under the helper's, which hangs under the worker's.
    (helpers_plan,) = db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (inner,)).fetchone()
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET plan_id=? WHERE id=?", (helpers_plan, into_worker))
        db.execute("UPDATE plans SET parent_plan_id=? WHERE owner_id='worker'", (helpers_plan,))

    assert _listed_again(db) == [None]


def test_a_chat_that_left_a_local_only_project_is_not_named_by_its_subagents_task(db):
    _worker(db, "worker", "owner")
    inner = _task(db, "worker")
    step = _handed(db, "owner", "worker")
    record_local_only_cut(db, thread_id="owner", from_project_id="sealed")

    reply = _listed(db, {"task_id": inner})
    assert reply["items"][0]["about"][0]["title"] == "Write the letter", "the task itself is not private"
    assert reply["items"][0]["about"][0]["plan_target"] is None
    assert step not in json.dumps(reply) and '"owner"' not in json.dumps(reply)


def test_a_task_whose_chat_was_deleted_opens_nothing(db):
    seed.add_thread(db, "other", project="home")
    task = _task(db, "other")
    assert _targets(db, {"task_id": task})[0]["thread_id"] == "other"
    db.commit()
    with write_transaction(db, scope="test_delete_chat") as connection:
        delete_thread_family(connection, ["other"])

    assert _listed_again(db) == [None]


def test_each_chat_is_judged_once_for_the_whole_reply(db, monkeypatch):
    judged = []
    monkeypatch.setattr(correction_points_private, "local_only_threads", lambda _db, threads: judged.extend(threads) or set())
    tasks = [_task(db, "owner"), _task(db, "agent")]

    assert None not in _targets(db, *({"task_id": task} for task in tasks))
    assert sorted(judged) == ["agent", "owner"]


def test_a_deleted_task_opens_nothing(db):
    assert _targets(db, {"task_id": "deleted-task"}) == [None]


def test_a_local_only_tasks_chat_is_never_named(db):
    hidden = _task(db, "inside", "Private task title")

    reply = _listed(db, {"task_id": hidden})
    assert reply["items"][0]["about"][0]["plan_target"] is None
    assert "inside" not in json.dumps(reply) and "Private task title" not in json.dumps(reply)


@pytest.mark.parametrize("project, path, outside", [
    ("home", "projects/home/letters.md", False),
    ("home", "standards/every-project.md", True),
    ("home", "projects/other/letters.md", True),
    ("home", "skills/letters/SKILL.md", False),
    ("home", "projects/home/../other/letters.md", True),
    (None, "standards/every-project.md", False),
])
def test_a_file_the_agents_chat_may_not_show_is_marked_as_the_document_viewer_would_refuse_it(
    db, tmp_path, project, path, outside,
):
    file = tmp_path / path
    (tmp_path / "projects" / "home").mkdir(parents=True, exist_ok=True)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("---\nname: letters\ndescription: Letters.\n---\n")
    seed.add_thread(db, "writer", project=project)
    subject = seed.message(db, "m1", "writer")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="instruction", instruction_file=path)

    (item,) = list_with_openings(db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, "sorted", limit=200, offset=0)["items"]
    assert item["instruction_file"]["outside_project"] is outside
    refused = False
    try:
        checked_read(str(file), scope_bases(project, db), db=db)
    except ReadRefused as problem:
        refused = problem.reason == "outside"
    assert refused is outside


@pytest.mark.parametrize("beside, path, outside", [
    ("home", "projects/home/letters.md", False),
    ("home", "projects/away/letters.md", True),
    (None, "projects/home/letters.md", False),
])
def test_a_subagents_file_is_judged_by_the_project_of_the_chat_it_is_shown_beside(db, tmp_path, beside, path, outside):
    for folder in ("home", "away"):
        (tmp_path / "projects" / folder).mkdir(parents=True)
    seed.add_project(db, "away")
    seed.add_thread(db, "lead", project=beside)
    seed.add_thread(db, "writer", project="away")
    db.execute("UPDATE threads SET spawned_by='lead' WHERE id='writer'")
    subject = seed.message(db, "m1", "writer")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="instruction", instruction_file=path)

    (item,) = list_with_openings(db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, "sorted", limit=200, offset=0)["items"]
    assert item["instruction_file"]["outside_project"] is outside


@pytest.mark.parametrize("path", ["projects/home/letters.md", "standards/letters.md"])
def test_a_file_replaced_by_a_link_that_loops_does_not_fail_the_list(db, tmp_path, path):
    file = tmp_path / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.symlink_to(file)
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="instruction", instruction_file=path)
    db.execute("DELETE FROM project_inference_policies")  # with a Local only project, its own check reads the file first

    (item,) = list_with_openings(db, PERSON, validate_scope(db, PERSON, "all", None), correction_list, "sorted", limit=200, offset=0)["items"]
    # Outside the project, Python 3.11 can't resolve the loop and later versions can, so only the inside answer is fixed.
    outside = item["instruction_file"].pop("outside_project")
    assert item["instruction_file"] == {"path": path, "name": "letters.md", "private": False}
    assert outside is False or path.startswith("standards/")


def test_rows_that_name_no_task_are_left_as_they_were(db):
    seed.sort(db, seed.message(db, "aside", "agent"), tier="not_correction")
    seed.sort_before_points(db, seed.message(db, "older", "agent"))
    seed.sort(db, seed.message(db, "sealed", "inside"), about=[{"task_id": _task(db, "inside")}])
    seed.message(db, "waits", "agent")
    scope = validate_scope(db, PERSON, "all", None)

    for name in ("waiting", "sorted", "set_aside"):
        assert list_with_openings(db, PERSON, scope, correction_list, name, limit=200, offset=0) == seed.listed(db, name)
