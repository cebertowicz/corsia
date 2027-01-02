"""An agent's read of a task on its own plan, when the goal it is read by sits on another plan."""

import pytest

from infra.project_fence import WITHHELD_LOCAL_ONLY
from plans import intent_creation, mutations, service, workflow_fields
from plans.boundary import PlanActor, mutate
from plans.current import read_current_status
from tests.child_parent_notice_helpers import db
from tests.plan_review_helpers import submit_review_evidence
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, thread

__all__ = ["db"]
GOAL = "Know whether Sunday opening pays."
STEPS = [{"id": "build", "title": "Estimate", "check": "c", "difficulty": "routine"}]


def _phase(db, owner, **fields):
    plan = service.ensure_plan("thread", owner, db=db)
    return service.add_node(plan.id, kind="phase", acceptance_criteria="done", **{"title": "Piece", **fields}, db=db)


def _move(db, name, *, local_only=None, project="project-2"):
    """Put ``name`` in another project, and turn cloud models off in ``local_only``, or in none."""
    db.execute("INSERT OR IGNORE INTO projects (id,name,created_at,updated_at) VALUES (?,?,'t','t')", (project,) * 2)
    db.execute("UPDATE threads SET project_id=? WHERE id=?", (project, name))
    if local_only is not None:
        db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,1)", (local_only,))
    db.commit()


def _read(db, node_id, reader, project):
    return read_current_status(actor=PlanActor(reader, "user-1", project), node_id=node_id, thread_id=None, db=db)


def _helper_task(db):
    """A task on a helper's own plan, read by the goal of the run whose step it was given."""
    above = _phase(db, AUTHOR, title="Sunday opening", intent="Open on the right days.")
    run = _phase(db, AUTHOR, title="Run", intent=GOAL, parent_id=above.id,
                 workflow_ref="general-work", workflow_version="v1")
    step = str(workflow_fields.build_run(db, run, STEPS, causing_executor=AUTHOR)[0]["id"])
    thread(db, "helper")
    service.transition_node(step, "active", db=db)
    mutations.attach_spawned_thread(step, "helper", db=db)
    plan = service.ensure_plan("thread", "helper", db=db)
    return str(service.add_node(
        plan.id, kind="task", title="Mine", acceptance_criteria="x",
        intent_node_id=intent_creation.canonical(db, step)["id"], db=db,
    ).id)


@pytest.mark.parametrize("local_only", ["project-1", None])
def test_a_helpers_own_task_takes_the_goal_and_names_from_the_plan_each_sits_on(db, local_only):
    own = _helper_task(db)
    _move(db, "helper", local_only=local_only)

    found = _read(db, own, "helper", "project-2")

    said = [found["intent"], found["intent_parent_title"], found["intent_owner_name"],
            found["canonical_intent"]["title"], found["canonical_intent"]["intent"]]
    assert found["title"] == "Mine"
    assert found["canonical_intent"]["node_id"]
    if local_only is None:
        assert None not in said and WITHHELD_LOCAL_ONLY not in said
    else:
        assert set(said) == {WITHHELD_LOCAL_ONLY}
        assert GOAL not in str(found)


@pytest.mark.parametrize("local_only", ["project-1", "project-3"])
def test_the_goal_and_the_delegating_task_are_each_judged_by_their_own_plan(db, local_only):
    thread(db, "elsewhere", spawned_by=None)
    thread(db, "helper")
    source = _phase(db, "elsewhere", title="Their piece", intent=GOAL)
    step = service.add_node(service.ensure_plan("thread", AUTHOR, db=db).id, kind="task", title="Estimate",
                            acceptance_criteria="x", intent_node_id=source.id, db=db)
    service.transition_node(step.id, "active", db=db)
    mutations.attach_spawned_thread(step.id, "helper", db=db)
    own = service.add_node(service.ensure_plan("thread", "helper", db=db).id, kind="task", title="Mine",
                           acceptance_criteria="x", intent_node_id=source.id, db=db)
    _move(db, "helper")
    _move(db, "elsewhere", project="project-3", local_only=local_only)

    found = _read(db, str(own.id), "helper", "project-2")

    goal = (found["intent"], found["canonical_intent"]["title"], found["canonical_intent"]["intent"])
    if local_only == "project-1":
        assert goal == (GOAL, "Their piece", GOAL)
        assert found["intent_owner_name"] != WITHHELD_LOCAL_ONLY
        assert found["intent_parent_title"] == WITHHELD_LOCAL_ONLY
    else:
        assert goal == (WITHHELD_LOCAL_ONLY,) * 3
        assert found["intent_owner_name"] == WITHHELD_LOCAL_ONLY
        assert found["intent_parent_title"] == "Estimate"


@pytest.mark.parametrize("local_only", ["project-2", None])
def test_a_phase_with_a_goal_from_another_chats_plan(db, local_only):
    thread(db, "elsewhere", spawned_by=None)
    source = _phase(db, "elsewhere", title="Their piece", intent=GOAL)
    mine = _phase(db, AUTHOR, title="Mine", intent_node_id=source.id)
    _move(db, "elsewhere", local_only=local_only)

    found = _read(db, str(mine.id), AUTHOR, "project-1")

    shown = (found["intent"], found["canonical_intent"]["title"], found["canonical_intent"]["intent"])
    assert shown == ((GOAL, "Their piece", GOAL) if local_only is None else (WITHHELD_LOCAL_ONLY,) * 3)
    if local_only is not None:
        assert GOAL not in str(found) and "Their piece" not in str(found)


def _archive(db, node_id):
    db.commit()
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET archived_at='2026-01-01T00:00:00+00:00' WHERE id=?", (node_id,))


def _send_back(db, node_id):
    service.transition_node(node_id, "active", actor_id="helper", db=db)
    submit_review_evidence(node_id, db=db, actor_id="helper")
    db.commit()
    node = service.get_node(node_id, db=db)
    mutate(node.plan_id, "reject", {"node_id": node_id, "feedback": "Again.", "expected_revision": node.revision},
           actor=PlanActor("helper", "user-1", "project-1"), provenance="test", mutation_id="send-back", db=db)


@pytest.mark.parametrize("local_only", ["project-1", None])
@pytest.mark.parametrize("leave", [_archive, _send_back])
def test_a_task_that_left_the_plan_reads_the_same_way(db, leave, local_only):
    own = _helper_task(db)
    leave(db, own)
    _move(db, "helper", local_only=local_only)

    found = _read(db, own, "helper", "project-2")

    assert (found["archived_at"] is None) == (leave is _send_back)
    shown = (found["canonical_intent"]["title"], found["canonical_intent"]["intent"])
    assert shown == (("Run", GOAL) if local_only is None else (WITHHELD_LOCAL_ONLY,) * 2)


def test_a_reader_inside_the_same_project_is_shown_them(db):
    own = _helper_task(db)
    _move(db, "nobody", local_only="project-1")

    found = _read(db, own, "helper", "project-1")

    assert found["intent"] == found["canonical_intent"]["intent"] == GOAL
