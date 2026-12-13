"""The first hand-over of a review step seeds the reviewer's own task.

A reviewer handed a workflow review step had no task of its own: its
``request_review`` on the owner's step was refused -- a thread mutates only its
own plan -- so the verdict could not land, and the review's model cost bound to
no node (the Dec 9-10 trials needed one artificial reject each time to get a
step to answer from). The hand-over now seeds one worker-owned task, by the one
mechanism the rejection path seeds its ``Revise:`` step with: exactly one open
worker step per hand-over, and none where one is already open.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

from automation.continuation import runner
from automation.continuation.sources.harvest import HarvestSource
from delegation_fixtures import deleg_db  # noqa: F401
from plans import (
    admission,
    delegation,
    intent_creation,
    mutations,
    node_creation,
    public,
    service,
)
from plans.boundary import PlanActor, mutate
from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES
from plans.delegate_attach import Step
from plans.usage_calls import binding_at_call_start, record_call_usage
from tests.external_harness_usage_helpers import persist_turn

NOW = "2026-08-01T00:00:00+00:00"
PARENT = "parent-1"
WORKER = "reviewer-1"
OWNER = PlanActor(PARENT, "u-test", "proj-1")
OWNER_ROW = {"id": PARENT, "user_id": "u-test", "project_id": "proj-1"}
INTENT = "Release notes a customer can follow without help."
FEEDBACK = "The rollback section misstates the order; fix it and retry."
MEASURED = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
_OPEN = ("pending", "active", "review_requested")


def _threads(db) -> None:
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,model,title,created_at,updated_at) "
        "VALUES (?,'u-test','proj-1','claude-code/opus','Parent','t','t')", (PARENT,),
    )
    db.execute(
        "INSERT INTO threads (id,user_id,project_id,spawned_by,model,title,created_at,updated_at) "
        "VALUES (?,'u-test','proj-1',?,'claude-code/sonnet','Reviewer','t','t')", (WORKER, PARENT),
    )
    db.commit()


def _review_step(db, plan_id: str, *, parent_id: str | None = None):
    """One workflow review step, created as the run builder creates it."""
    if parent_id is None:
        parent_id = service.add_node(
            plan_id, kind="phase", title="Ship the notes", acceptance_criteria="Shipped",
            intent=INTENT, db=db,
        ).id
    node = node_creation.create_node(
        db, plan_id, kind="task", title="Review the notes",
        acceptance_criteria="Every step in the notes works as written",
        parent_id=parent_id, order_key=None, description="Read each section as a customer.",
        workflow_ref="ship", workflow_version="v1", workflow_step="review",
        difficulty="routine", size="unknown", checkpoint_exception=False, assignee=None,
        spawn_kind=None, watchdog_budget_seconds=None, follow_up_of=None, actor_id=None,
        provenance="plans.workflow_run", node_id=service._id(),
        intent_node_id=parent_id, workflow_by="reviewer", workflow_settle=None,
    )
    service.transition_node(node.id, "active", db=db)
    db.commit()
    return service._node_row(db, node.id)


def _hand_over(db, node_id: str) -> None:
    """The real hand-over route the delegate tools run through."""
    plan_id = service._node_row(db, node_id)["plan_id"]
    public.hand_over_delegated_step(
        Step(str(plan_id), str(node_id), "Review the notes"), WORKER, OWNER_ROW, db=db,
    )
    db.commit()


def _open_worker_steps(db) -> list:
    plan = db.execute(
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=?", (WORKER,),
    ).fetchone()
    if plan is None:
        return []
    marks = ",".join("?" for _ in _OPEN)
    return db.execute(
        f"SELECT * FROM plan_nodes WHERE plan_id=? AND archived_at IS NULL"
        f" AND state IN ({marks}) ORDER BY rowid",
        (plan["id"], *_OPEN),
    ).fetchall()


def _take_up(db, node_id: str, actor: str) -> None:
    """The worker takes the step up, as any task: selection is explicit."""
    service.transition_node(node_id, "active", actor_id=actor, db=db)
    revision = service.get_node(node_id, db=db).revision
    admission.start(node_id, expected_revision=revision, actor_id=actor, provenance="test", db=db)


def _sweep(db) -> None:
    asyncio.run(runner.sweep(
        NOW, db=db, sources=[HarvestSource()], deliver=AsyncMock(return_value=True),
    ))


def _revision_of(db, node_id: str):
    rows = db.execute(
        "SELECT * FROM plan_nodes WHERE follow_up_of=? ORDER BY rowid", (node_id,),
    ).fetchall()
    assert len(rows) == 1, [r["id"] for r in rows]
    return rows[0]


def _payloads(db, node_id: str, event: str) -> list[dict]:
    return [
        json.loads(row["payload_json"] or "{}")
        for row in db.execute(
            "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=? "
            "ORDER BY created_at,rowid", (node_id, event),
        ).fetchall()
    ]


def test_first_handover_of_a_review_step_seeds_one_worker_task(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    step = _review_step(deleg_db, plan_id)

    _hand_over(deleg_db, step["id"])

    seeded = _open_worker_steps(deleg_db)
    assert len(seeded) == 1
    row = seeded[0]
    assert row["title"] == "Review: Review the notes"
    assert row["acceptance_criteria"] == step["acceptance_criteria"]
    assert row["intent_node_id"] == intent_creation.canonical(deleg_db, step["id"])["id"]
    assert row["state"] == "pending"
    # The reviewer's brief is the task's description, bounded as a revision's
    # feedback is: the worker reads from its own plan what it judges against.
    brief = row["description"] or ""
    assert "reviewer for the workflow step" in brief
    assert len(brief.encode()) <= REVISION_BRIEF_MAX_BYTES


def test_the_reviewers_verdict_on_its_own_task_settles_the_owner_step(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    step = _review_step(deleg_db, plan_id)
    _hand_over(deleg_db, step["id"])
    seeded = _open_worker_steps(deleg_db)[0]

    _take_up(deleg_db, seeded["id"], WORKER)
    # The verdict lands on the reviewer's own task; the owner's step is outside
    # its scope, and was always.
    mutations.request_review(
        seeded["id"], evidence="Every section works as written", verdict="pass",
        actor_id=WORKER, provenance="test.review", db=deleg_db,
    )
    deleg_db.commit()
    _sweep(deleg_db)

    # The same harvest the revision path's resubmit rides: the owner's step
    # went to review through it before the verdict settled it.
    assert deleg_db.execute(
        "SELECT 1 FROM plan_node_events WHERE node_id=? AND event='state_transition'"
        " AND new_state='review_requested' AND provenance='plan.delegation_harvest'",
        (step["id"],),
    ).fetchone() is not None
    owner = deleg_db.execute(
        "SELECT state FROM plan_nodes WHERE id=?", (step["id"],),
    ).fetchone()
    assert owner["state"] == "accepted"
    settled = deleg_db.execute(
        "SELECT verification_result, payload_json FROM plan_node_events"
        " WHERE node_id=? AND event='state_transition' AND new_state='accepted'",
        (step["id"],),
    ).fetchone()
    assert settled is not None
    assert settled["verification_result"] == "passed"
    assert json.loads(settled["payload_json"] or "{}").get("verified_by") == WORKER
    # The verdict rode the reviewer's own task's evidence, as a revised step's
    # resubmit carries its own.
    submitted = _payloads(deleg_db, seeded["id"], "review_evidence_submitted")
    assert submitted[-1]["verdict"] == "pass"


def test_the_reviewers_turn_usage_binds_to_its_task_and_rolls_up(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    step = _review_step(deleg_db, plan_id)
    _hand_over(deleg_db, step["id"])
    seeded = _open_worker_steps(deleg_db)[0]
    _take_up(deleg_db, seeded["id"], WORKER)

    persist_turn(WORKER, "turn-1")
    record_call_usage(
        WORKER, "test-model", MEASURED, source="conversation",
        turn_id="turn-1", usage_key="provider-call:1",
        binding=binding_at_call_start(WORKER),
    )

    rows = [
        (r["plan_node_id"], r["plan_usage_role"], r["plan_commitment_id"], r["plan_attempt_id"])
        for r in deleg_db.execute(
            "SELECT * FROM llm_usage WHERE turn_id='turn-1'",
        ).fetchall()
    ]
    attempt = deleg_db.execute(
        "SELECT id FROM plan_node_attempts WHERE node_id=? AND executor_thread_id=?",
        (seeded["id"], WORKER),
    ).fetchone()["id"]
    assert rows == [(seeded["id"], "delegation", step["commitment_id"], attempt)]

    # The cost rolls up to the owner's step: the review's cost lands on the
    # task that owns the work, not on nothing. The worker's plan hangs off the
    # owner plan from the attach, so one projection reads both.
    from plans import node_cost

    worker_plan = deleg_db.execute(
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=?", (WORKER,),
    ).fetchone()["id"]
    projection = node_cost.project_many([plan_id, worker_plan], db=deleg_db)
    assert projection[worker_plan][seeded["id"]]["own"]["tokens"]["known"] == MEASURED["total_tokens"]
    assert projection[plan_id][step["id"]]["rolled"]["tokens"]["known"] == MEASURED["total_tokens"]


def test_a_reject_of_a_review_step_still_seeds_exactly_one_revise_step(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    phase = service.add_node(
        plan_id, kind="phase", title="Ship the notes", acceptance_criteria="Shipped",
        intent=INTENT, db=deleg_db,
    )
    step = _review_step(deleg_db, plan_id, parent_id=phase.id)
    sibling = service.add_node(
        plan_id, kind="task", title="Draft the notes", acceptance_criteria="Drafted",
        parent_id=phase.id, db=deleg_db,
    )
    deleg_db.commit()

    # The reviewer worked a sibling of this step's work before: fresh_reviewer
    # holds its return from settling the step, and its author judges it.
    mutations.attach_spawned_thread(sibling.id, WORKER, db=deleg_db)
    delegation.detach_spawned_thread(sibling.id, reason="hand-over moved", db=deleg_db)
    deleg_db.commit()

    _hand_over(deleg_db, step["id"])
    seeded = _open_worker_steps(deleg_db)
    assert len(seeded) == 1  # the first hand-over's 'Review:' step
    review_step = seeded[0]

    _take_up(deleg_db, review_step["id"], WORKER)
    mutations.request_review(
        review_step["id"], evidence="The rollback section misstates the order",
        verdict="fail", actor_id=WORKER, provenance="test.review", db=deleg_db,
    )
    deleg_db.commit()
    _sweep(deleg_db)

    # The harvest left the step for its author: this reviewer has seen the work.
    assert service.get_node(step["id"], db=deleg_db).state == "review_requested"

    result = mutate(
        plan_id, "reject",
        {
            "node_id": step["id"], "feedback": FEEDBACK,
            "expected_revision": service._node_row(deleg_db, step["id"])["revision"],
        },
        actor=OWNER, provenance="test.rejection", mutation_id=uuid.uuid4().hex, db=deleg_db,
    ).result

    # Exactly one open worker step: the rejection's 'Revise:', and no second
    # step beside it from the attach -- a revision of a review step is itself
    # a review step, and the attach seeds by the one mechanism.
    open_steps = _open_worker_steps(deleg_db)
    assert len(open_steps) == 1
    revise = open_steps[0]
    assert revise["title"] == "Revise: Review the notes"
    assert revise["description"] == FEEDBACK
    assert revise["state"] == "pending"
    # The first hand-over's 'Review:' step is closed, not left open beside it.
    assert service.get_node(review_step["id"], db=deleg_db).state == "closed"
    revision = _revision_of(deleg_db, step["id"])
    assert result["revision"]["node_id"] == revision["id"]
    assert _payloads(deleg_db, revision["id"], "revision_created")[-1]["worker_step_id"] == revise["id"]


def test_a_reject_seeds_its_revise_step_despite_another_open_worker_step(deleg_db):
    """Reject creates its 'Revise:' step unconditionally, even when the worker
    holds another open step outside this verdict.

    The hand-over guard keys on the handed step's canonical intent -- a key
    wider than one hand-over: a task the worker adds in its own plan inherits
    it, and a revision shares it. Gating the rejection path on that guard skips
    the 'Revise:' step on any open worker step sharing the intent, leaving the
    revision without a worker_step_id. The rejection path creates instead.
    """
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    phase = service.add_node(
        plan_id, kind="phase", title="Ship the notes", acceptance_criteria="Shipped",
        intent=INTENT, db=deleg_db,
    )
    step = _review_step(deleg_db, plan_id, parent_id=phase.id)
    sibling = service.add_node(
        plan_id, kind="task", title="Draft the notes", acceptance_criteria="Drafted",
        parent_id=phase.id, db=deleg_db,
    )
    deleg_db.commit()

    mutations.attach_spawned_thread(sibling.id, WORKER, db=deleg_db)
    delegation.detach_spawned_thread(sibling.id, reason="hand-over moved", db=deleg_db)
    deleg_db.commit()

    _hand_over(deleg_db, step["id"])
    review_step = _open_worker_steps(deleg_db)[0]
    _take_up(deleg_db, review_step["id"], WORKER)
    mutations.request_review(
        review_step["id"], evidence="The rollback section misstates the order",
        verdict="fail", actor_id=WORKER, provenance="test.review", db=deleg_db,
    )
    deleg_db.commit()
    _sweep(deleg_db)

    # The worker adds a task of its own after the harvest. Added without an
    # explicit intent it inherits the step's canonical intent, so this open
    # step shares the key the hand-over guard reads, and sits outside the
    # verdict the reject is about.
    worker_plan = deleg_db.execute(
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=?", (WORKER,),
    ).fetchone()["id"]
    extra = service.add_node(
        worker_plan, kind="task", title="Extra", acceptance_criteria="Done", db=deleg_db,
    )
    extra_intent = deleg_db.execute(
        "SELECT intent_node_id FROM plan_nodes WHERE id=?", (extra.id,),
    ).fetchone()["intent_node_id"]
    assert extra_intent == intent_creation.canonical(deleg_db, step["id"])["id"]
    deleg_db.commit()

    result = mutate(
        plan_id, "reject",
        {
            "node_id": step["id"], "feedback": FEEDBACK,
            "expected_revision": service._node_row(deleg_db, step["id"])["revision"],
        },
        actor=OWNER, provenance="test.rejection", mutation_id=uuid.uuid4().hex, db=deleg_db,
    ).result

    open_steps = _open_worker_steps(deleg_db)
    revise = [s for s in open_steps if s["title"] == "Revise: Review the notes"]
    assert len(revise) == 1, [s["title"] for s in open_steps]
    revision = _revision_of(deleg_db, step["id"])
    assert _payloads(deleg_db, revision["id"], "revision_created")[-1]["worker_step_id"] == revise[0]["id"]


def test_an_idempotent_reattach_of_the_same_worker_seeds_nothing_again(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    step = _review_step(deleg_db, plan_id)
    _hand_over(deleg_db, step["id"])
    seeded = _open_worker_steps(deleg_db)
    assert len(seeded) == 1

    # A retry of the same hand-over: the epoch is already valid.
    mutations.attach_spawned_thread(step["id"], WORKER, db=deleg_db)
    deleg_db.commit()

    assert [row["id"] for row in _open_worker_steps(deleg_db)] == [seeded[0]["id"]]


def test_a_non_review_delegation_seeds_nothing(deleg_db):
    _threads(deleg_db)
    plan_id = service.ensure_plan("thread", PARENT, db=deleg_db).id
    step = service.add_node(
        plan_id, kind="task", title="Draft the brief",
        acceptance_criteria="The brief is written", db=deleg_db,
    )
    service.transition_node(step.id, "active", actor_id=PARENT, db=deleg_db)
    deleg_db.commit()

    public.hand_over_delegated_step(
        Step(plan_id, step.id, "Draft the brief"), WORKER, OWNER_ROW, db=deleg_db,
    )
    deleg_db.commit()

    assert _open_worker_steps(deleg_db) == []
