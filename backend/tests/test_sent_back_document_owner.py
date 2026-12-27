"""A document still belongs to the work it was made for after its step is sent back.

A send-back closes the step and carries the work on as a revision, so the
document's owner is the latest revision of that step, not the closed step it was
registered for. An ``attention`` link is not the step's work and stays as it was.

Every case is built through the real routes: a turn's registration, the review
routes, ``rejection.reject_submission``, ``artifact_links.link``, a document's
re-registration and hand-off, and delivered document comments.

A send-back settles the step, and settling retires its owner registration
unless the document is exempt (``registry.retirement_predicate``). A retired row
still names the step it was retired from through the event that retired it, so
the work a send-back left behind stays findable: a comment arriving after the
send-back finds the revision, and so does one arriving before it.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from automation.continuation import runner
from automation.continuation.sources.harvest import HarvestSource
from doc_feedback_helpers import add_comment, add_person_comment, batches, seed_document, seed_thread
from doceditor import feedback_batches
from infra.database import get_db
from plans import (
    archival,
    artifact_links,
    boundary,
    closure,
    comment_task_spot,
    mutations,
    related_work,
    rejection,
    service,
)
from registry import models as registry_models, ownership
from registry.registration_writer import RegistrationOrigin
from tests.plan_review_helpers import submit_review_evidence
from tests.plan_writer_authorizer import raw_plan_seed


def _plan(db, thread_id: str = "owner") -> str:
    """The owner's plan, with the commenting agent's thread the comments come from."""
    seed_thread(db, thread_id)
    seed_thread(db, "author", title="Reviewer")
    return service.ensure_plan("thread", thread_id, db=db).id


def _step(db, plan_id: str, title: str, *, parent_id: str | None = None, **fields) -> str:
    return str(service.add_node(
        plan_id, kind="task", title=title, acceptance_criteria="done", intent=title,
        parent_id=parent_id, actor_id=None, db=db, **fields,
    ).id)


def _run(db, plan_id: str, title: str) -> str:
    """One workflow run as its own top-level item."""
    return str(service.add_node(
        plan_id, kind="phase", title=title, acceptance_criteria="done", intent=title,
        workflow_ref="sdlc-process", workflow_step="build", difficulty="routine",
        actor_id=None, db=db,
    ).id)


def _activate(db, node_id: str) -> None:
    service.transition_node(node_id, "active", actor_id=None, provenance="test", db=db)


def _review(db, node_id: str) -> None:
    """Put one step into review through the evidence route."""
    if service.get_node(node_id, db=db).state == "pending":
        _activate(db, node_id)
    submit_review_evidence(node_id, db=db, actor_id="author")


def _accept(db, node_id: str) -> None:
    service.transition_node(
        node_id, "accepted", actor_id=None, provenance="test", db=db,
        verification_result="passed", verified_by="reviewer",
    )


def _send_back(db, node_id: str, *, feedback: str = "Cover the rest.") -> str:
    """Send one reviewed step back; return the revision the send-back created."""
    _review(db, node_id)
    _rejected, revision, _replayed = rejection.reject_submission(
        node_id, feedback=feedback, actor_id="parent", db=db,
    )
    db.commit()
    return str(revision.id)


def _bind(db, plan_id: str, node_id: str, external_id: str, *, thread_id: str = "owner") -> str:
    """Register the document at ``external_id`` for one step, as that step's own turn does.

    The turn identity is what binds the registration to the step; the step is
    active and unselected, so the binding comes from the turn's own snapshot.
    Registering again for another step rebinds the one row.
    """
    turn_id = f"turn-{uuid.uuid4().hex[:8]}"
    name = external_id.rsplit("/", 1)[-1]
    # One turn is live per thread, so the previous one for this thread is over.
    db.execute("DELETE FROM active_turns WHERE thread_id=?", (thread_id,))
    db.execute(
        """INSERT INTO active_turns
           (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,
            plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role)
           VALUES (?,?,0,'native/test','running','t0','boot',?,?,?,?,?)""",
        (
            turn_id, thread_id, plan_id, node_id, f"attempt-{turn_id}",
            service._node_row(db, node_id)["commitment_id"], "execution",
        ),
    )
    db.commit()
    artifact = registry_models.register_artifact(
        integration="local", type="document", external_id=external_id,
        parent_thread_id=thread_id, title=name, path=external_id,
        retention="ephemeral", metadata={"zone": "workspace"},
        origin=RegistrationOrigin(thread_id, turn_id, "artifact_tool"), db=db,
    )
    db.commit()
    return str(artifact["id"])


def _register_for(db, plan_id: str, node_id: str, name: str, *, thread_id: str = "owner") -> str:
    """Register one document for a step and return its identity."""
    return _bind(db, plan_id, node_id, f"/workspace/shared/{name}", thread_id=thread_id)


def _owner(db, plan_id: str, artifact_id: str):
    """The id of the task a document belongs to, or None."""
    row = comment_task_spot.owning_node(db, plan_id, artifact_id)
    return None if row is None else str(row["id"])


def _delivered_page_task(db, artifact_id: str, *, person: bool = True) -> str:
    """One delivered comment on a document, and the task it opens.

    A person's comment goes out at once, as the due sweep does; an agent's waits
    for its quiet period, so the test ends the batch here.
    """
    if person:
        add_person_comment(db, artifact_id)
        return str(next(b for b in batches(db) if b["author_kind"] == "user")["delivered_node_id"])
    add_comment(db, artifact_id)
    feedback_batches.close_batch(db, batches(db, state="open")[0]["id"], "quiet")
    return str(next(b for b in batches(db) if b["delivered_node_id"])["delivered_node_id"])


def _top(db, plan_id: str) -> list[tuple[str, str]]:
    """The plan's top-level items in order, as (id, title)."""
    return [
        (str(row["id"]), str(row["title"])) for row in db.execute(
            "SELECT id, title FROM plan_nodes WHERE plan_id=? AND parent_id IS NULL "
            "AND archived_at IS NULL ORDER BY order_key, id",
            (plan_id,),
        ).fetchall()
    ]


def _sits_right_after(db, plan_id: str, first: str, second: str) -> bool:
    """Whether ``second`` is the top-level item right below ``first``."""
    order = [node_id for node_id, _title in _top(db, plan_id)]
    return first in order and order.index(second) == order.index(first) + 1


def test_a_registered_document_owns_its_latest_revision_at_every_state(isolated_db):
    """Sent back once: the revision owns it while it is pending, active, in review and accepted."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)

        assert _owner(db, plan_id, artifact_id) == revision
        _activate(db, revision)
        assert _owner(db, plan_id, artifact_id) == revision
        _review(db, revision)
        assert service.get_node(revision, db=db).state == "review_requested"
        assert _owner(db, plan_id, artifact_id) == revision
        _accept(db, revision)
        assert _owner(db, plan_id, artifact_id) == revision
    finally:
        db.close()


def test_each_further_send_back_moves_the_document_to_the_newest_revision(isolated_db):
    """Three send-backs on the one document: the owner is always the newest revision."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)

        current = step
        for round_number in range(3):
            current = _send_back(db, current, feedback=f"Round {round_number + 1}")
            assert service.get_node(current, db=db).state == "pending"
            assert _owner(db, plan_id, artifact_id) == current
    finally:
        db.close()


def test_a_result_linked_document_owns_its_latest_revision(isolated_db):
    """A document a task only took as its result follows that task's revisions too."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = seed_document(db, "owner", name="page.md")
        artifact_links.link(step, artifact_id, "result", actor_id=None, provenance="test", db=db)
        db.commit()
        revision = _send_back(db, step)

        assert _owner(db, plan_id, artifact_id) == revision
    finally:
        db.close()


def test_a_comment_on_a_sent_back_document_lands_after_its_revision(isolated_db):
    """The comment's task sits beside the revision, and working the revision is related to it."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        later = _step(db, plan_id, "Later work")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)

        page_task = _delivered_page_task(db, artifact_id, person=False)

        # Beside the revision, not last: the plan's order is priority.
        assert _sits_right_after(db, plan_id, revision, page_task)
        assert _top(db, plan_id)[-1][0] == later
        assert service.get_node(page_task, db=db).parent_id is None
        assert related_work.to_page_task(db, revision, page_task)
    finally:
        db.close()


def test_a_comment_on_a_step_in_a_workflow_run_lands_after_the_run(isolated_db):
    """A revision inside a run is still its run's work: the task lands after the run, as before."""
    db = get_db()
    try:
        plan_id = _plan(db)
        run = _run(db, plan_id, "Delivery run")
        step = _step(db, plan_id, "Build it", parent_id=run)
        other = _run(db, plan_id, "Another run")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)

        page_task = _delivered_page_task(db, artifact_id, person=False)

        assert _sits_right_after(db, plan_id, run, page_task)
        assert service.get_node(page_task, db=db).parent_id is None
        assert related_work.to_page_task(db, revision, page_task)
    finally:
        db.close()


def test_a_persons_first_comment_after_a_send_back_lands_after_its_revision(isolated_db):
    """The send-back retired the registration; the person's first comment still lands beside the revision."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        later = _step(db, plan_id, "Later work")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)

        page_task = _delivered_page_task(db, artifact_id)

        assert _sits_right_after(db, plan_id, revision, page_task)
        assert _top(db, plan_id)[-1][0] == later
        assert service.get_node(page_task, db=db).parent_id is None
        assert related_work.to_page_task(db, revision, page_task)
    finally:
        db.close()


def test_an_agents_first_comment_after_a_send_back_lands_after_its_revision(isolated_db):
    """An agent's comment is the same: no person's comment came first."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        later = _step(db, plan_id, "Later work")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)

        page_task = _delivered_page_task(db, artifact_id, person=False)

        assert _sits_right_after(db, plan_id, revision, page_task)
        assert _top(db, plan_id)[-1][0] == later
        assert related_work.to_page_task(db, revision, page_task)
    finally:
        db.close()


def test_a_document_owns_its_revision_the_moment_its_step_is_sent_back(isolated_db):
    """No comment at all yet: the retired row's event still names the step's revision."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)

        assert db.execute(
            "SELECT retired_at FROM artifact_registrations WHERE artifact_id=?", (artifact_id,),
        ).fetchone()[0] is not None
        assert _owner(db, plan_id, artifact_id) == revision
    finally:
        db.close()


def test_each_further_send_back_with_no_comment_moves_the_document_on(isolated_db):
    """Three send-backs, never a comment: the newest event names the newest revision."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")

        current = step
        for round_number in range(3):
            current = _send_back(db, current, feedback=f"Round {round_number + 1}")
            assert _owner(db, plan_id, artifact_id) == current
    finally:
        db.close()


def test_an_accepted_steps_retired_registration_owns_nothing(isolated_db):
    """A step that was accepted, not sent back, left no revision: nothing owns it, as today."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        later = _step(db, plan_id, "Later work")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        _review(db, step)
        _accept(db, step)
        assert db.execute(
            "SELECT retired_at FROM artifact_registrations WHERE artifact_id=?", (artifact_id,),
        ).fetchone()[0] is not None
        assert _owner(db, plan_id, artifact_id) is None

        page_task = _delivered_page_task(db, artifact_id)

        assert _owner(db, plan_id, artifact_id) is None
        # Where an ownerless task goes: last, not beside the accepted step.
        assert _top(db, plan_id)[-1][0] == page_task
        assert not _sits_right_after(db, plan_id, step, page_task)
    finally:
        db.close()


def test_a_later_registration_that_settled_is_the_newest_event(isolated_db):
    """Sent back, then registered again for a task that was accepted: that accept is the newest event."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)
        assert _owner(db, plan_id, artifact_id) == revision

        taken = _step(db, plan_id, "Take the page on")
        assert _register_for(db, plan_id, taken, "page.md") == artifact_id
        _review(db, taken)
        _accept(db, taken)

        assert _owner(db, plan_id, artifact_id) is None
    finally:
        db.close()


def test_a_live_registration_for_another_open_task_wins_over_the_send_back(isolated_db):
    """The row is live again for an open task, so the retired event is not read at all."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)

        taken = _step(db, plan_id, "Take the page on")
        assert _register_for(db, plan_id, taken, "page.md") == artifact_id

        assert _owner(db, plan_id, artifact_id) == taken
    finally:
        db.close()


def test_a_document_handed_to_another_agents_plan_owns_nothing_there(isolated_db):
    """The retired event names a step in the old plan, so the new owner's plan gets nothing."""
    db = get_db()
    try:
        plan_id = _plan(db)
        seed_thread(db, "other", title="New owner")
        other_plan = service.ensure_plan("thread", "other", db=db).id
        step = _step(db, plan_id, "Write the page")
        artifact_id = _bind(db, plan_id, step, "/workspace/shared/page.md")
        revision = _send_back(db, step)
        assert _owner(db, plan_id, artifact_id) == revision

        ownership.rehome_artifact(
            integration="local", type="document", external_id="/workspace/shared/page.md",
            new_owner_thread_id="other", actor_thread_id="owner", authority="test",
            reason="Handed on", source_path="test", db=db,
        )
        db.commit()

        assert _owner(db, other_plan, artifact_id) is None
    finally:
        db.close()


def test_the_retired_steps_revision_comes_before_another_tasks_result(isolated_db):
    """Sources keep their order: the retired step's revision beats another live task's result link."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        revision = _send_back(db, step)
        elsewhere = _step(db, plan_id, "Another live task")
        artifact_links.link(elsewhere, artifact_id, "result", actor_id=None, provenance="test", db=db)
        db.commit()

        assert _owner(db, plan_id, artifact_id) == revision
    finally:
        db.close()


def test_a_document_whose_last_revision_is_closed_owns_nothing(isolated_db):
    """A revision that was itself closed is settled work, as today."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)
        closure.close_node(revision, reason="Stopped", actor_id=None, provenance="test", db=db)

        assert _owner(db, plan_id, artifact_id) is None
    finally:
        db.close()


def test_an_archived_revision_owns_nothing(isolated_db):
    """An archived revision is skipped, and the step it came from is closed: nothing owns it."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)
        archival.archive_node(revision, actor_id=None, provenance="test", db=db)
        db.commit()

        assert _owner(db, plan_id, artifact_id) is None
    finally:
        db.close()


def test_a_revision_under_a_closed_parent_owns_nothing(isolated_db):
    """Work under a closed branch counts nowhere, as today."""
    db = get_db()
    try:
        plan_id = _plan(db)
        branch = str(service.add_node(
            plan_id, kind="phase", title="Branch", acceptance_criteria="done", intent="Branch",
            actor_id=None, db=db,
        ).id)
        step = _step(db, plan_id, "Write the page", parent_id=branch)
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)
        # No route closes a parent while its child is open, so the shape is seeded.
        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET state='closed' WHERE id=?", (branch,))
        db.commit()

        assert _owner(db, plan_id, artifact_id) is None
    finally:
        db.close()


def test_an_accept_follow_up_is_not_a_revision(isolated_db):
    """What accepting a step leaves over is a follow-up, not the step's revision."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        _review(db, step)
        _node, follow_up = service.accept_with_follow_up(
            step, title="Then the follow-up", acceptance_criteria="done",
            verification_result="passed", verified_by="reviewer", db=db,
        )
        db.commit()

        assert follow_up.follow_up_of == step
        assert _owner(db, plan_id, artifact_id) == step
    finally:
        db.close()


def test_the_registered_steps_revisions_come_before_another_tasks_result(isolated_db):
    """Sources keep their order: the registered step's revision beats another live task's result link."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        add_person_comment(db, artifact_id)
        revision = _send_back(db, step)
        elsewhere = _step(db, plan_id, "Another live task")
        artifact_links.link(elsewhere, artifact_id, "result", actor_id=None, provenance="test", db=db)
        db.commit()

        assert _owner(db, plan_id, artifact_id) == revision
    finally:
        db.close()


def test_an_attention_link_on_a_sent_back_step_owns_nothing(isolated_db):
    """A review ask is not the step's work, so a send-back does not move it on."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = seed_document(db, "owner", name="page.md")
        artifact_links.link(step, artifact_id, "attention", actor_id=None, provenance="test", db=db)
        db.commit()
        _send_back(db, step)

        assert _owner(db, plan_id, artifact_id) is None
    finally:
        db.close()


def test_owning_node_reads_the_revision_chain_by_its_index(isolated_db):
    """No full scan of the tables a send-back's history lives in: the chain is read through ``idx_plan_nodes_follow_up``."""
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        _send_back(db, step)

        recorder = _PlanRecorder(db)
        _owner(recorder, plan_id, artifact_id)
        details = [line for plan in recorder.plans for line in plan]
        # First the cost this change must not add: a walk over the plan's rows or
        # the registration history.
        assert not [
            line for line in details
            if line.split()[0] == "SCAN"
            and line.split()[1] in {"plan_nodes", "plan_node_events", "artifact_registration_events"}
        ], details
        assert any("idx_plan_nodes_follow_up" in line for line in details), details
    finally:
        db.close()


class _PlanRecorder:
    """A connection that keeps the query plan of every statement ``owning_node`` runs."""

    def __init__(self, db):
        self._db, self.plans = db, []

    def __getattr__(self, name):
        return getattr(self._db, name)

    def execute(self, sql, params=()):
        if any(table in sql for table in
               ("plan_nodes", "plan_node_events", "artifact_registrations", "artifact_registration_events")):
            self.plans.append([str(row[-1]) for row in self._db.execute(f"EXPLAIN QUERY PLAN {sql}", params)])
        return self._db.execute(sql, params)


# A delegated step: the lead sends it back and the worker revises in its own plan.


def _delegation(db) -> tuple[str, str]:
    """The lead's plan and the plan of a worker it spawned."""
    lead_plan = _plan(db)
    for worker in ("worker", "other"):
        seed_thread(db, worker)
        db.execute("UPDATE threads SET spawned_by='owner' WHERE id=?", (worker,))
    db.commit()
    return lead_plan, service.ensure_plan("thread", "worker", db=db).id


def _hand_over(db, lead_plan: str, title: str) -> str:
    """One lead step delegated to the worker."""
    step = _step(db, lead_plan, title, spawn_kind="claude-code")
    _activate(db, step)
    mutations.attach_spawned_thread(step, "worker", db=db)
    db.commit()
    return step


def _return(db, *worker_steps: str) -> None:
    """The worker puts its steps up for review, its turn ends and the return is harvested."""
    for step in worker_steps:
        if service.get_node(step, db=db).state == "pending":
            service.transition_node(step, "active", actor_id="worker", db=db)
        submit_review_evidence(step, db=db, actor_id="worker")
    db.execute("DELETE FROM active_turns WHERE thread_id='worker'")
    db.commit()
    asyncio.run(runner.sweep(
        "2026-08-01T00:00:00+00:00", db=db, sources=[HarvestSource()],
        deliver=AsyncMock(return_value=True),
    ))


def _reject(db, node_id: str, feedback: str = "Cover the rest.") -> tuple[str, str]:
    """The lead sends a returned step back: its revision and the worker's ``Revise:`` step."""
    assert service.get_node(node_id, db=db).state == "review_requested"
    _rejected, revision, _replayed = rejection.reject_submission(
        node_id, feedback=feedback, actor_id="owner", db=db,
    )
    db.commit()
    return str(revision.id), rejection._revision_worker_step_id(db, revision.id)


def _document(db, worker_plan: str, step: str, name: str, how: str) -> str:
    """One document of a worker's step: registered for it, or only its result."""
    if how == "registered":
        _activate(db, step)
        return _register_for(db, worker_plan, step, name, thread_id="worker")
    artifact_id = seed_document(db, "worker", name=name)
    artifact_links.link(step, artifact_id, "result", actor_id=None, provenance="test", db=db)
    db.commit()
    return artifact_id


def _page_task(db, artifact_id: str) -> str:
    """A person's comment on this document, and the task it opens."""
    add_person_comment(db, artifact_id)
    return next(
        str(batch["delivered_node_id"])
        for batch in batches(db) if batch["artifact_id"] == artifact_id
    )


@pytest.mark.parametrize("how", ["registered", "result"])
@pytest.mark.parametrize("rounds", [1, 3])
def test_a_workers_document_follows_the_newest_revise_step(isolated_db, how, rounds):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        current = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, current, "page.md", how)
        for round_number in range(rounds):
            _return(db, current)
            delegated, current = _reject(db, delegated, f"Round {round_number + 1}")
            assert _owner(db, worker_plan, artifact_id) == current
        # Added after the sends back: an open step would keep the worker from returning.
        later = _step(db, worker_plan, "Later work")

        page_task = _page_task(db, artifact_id)

        assert _owner(db, worker_plan, artifact_id) == current
        assert _sits_right_after(db, worker_plan, current, page_task)
        assert _top(db, worker_plan)[-1][0] == later
        _activate(db, current)
        assert related_work.to_page_task(db, current, page_task)
    finally:
        db.close()


def _mark_done(db, worker_plan: str, step: str) -> None:
    """The worker finishes its own step with ``mark_done``, so nothing of it is up for review."""
    if service.get_node(step, db=db).state == "pending":
        service.transition_node(step, "active", actor_id="worker", db=db)
    boundary.mutate(worker_plan, "mark_done", {
        "node_id": step, "expected_revision": service.get_node(step, db=db).revision,
        "evidence": "Written and checked.", "verification_result": "passed",
    }, actor=boundary.PlanActor("worker", "owner-token", None), provenance="test",
        mutation_id=uuid.uuid4().hex, db=db)
    db.commit()
    assert service.get_node(step, db=db).state == "accepted"


@pytest.mark.parametrize("how", ["registered", "result"])
@pytest.mark.parametrize("another_returned", [False, True])
def test_a_step_done_before_the_return_is_sent_back_with_its_hand_over(isolated_db, how, another_returned):
    """The hand-over is what is sent back: a step the worker had already finished goes on with it."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        step = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, step, "page.md", how)
        _mark_done(db, worker_plan, step)
        _return(db, *([_step(db, worker_plan, "Check the page")] if another_returned else []))

        _revision, revise = _reject(db, delegated)
        later = _step(db, worker_plan, "Later work")
        page_task = _page_task(db, artifact_id)

        assert _owner(db, worker_plan, artifact_id) == revise
        assert _sits_right_after(db, worker_plan, revise, page_task)
        assert _top(db, worker_plan)[-1][0] == later
        _activate(db, revise)
        assert related_work.to_page_task(db, revise, page_task)
    finally:
        db.close()


def test_a_done_revise_step_moves_on_with_the_next_send_back(isolated_db):
    """Every round finished with ``mark_done``: the document still reaches the newest step."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        current = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, current, "page.md", "result")
        for round_number in range(3):
            _mark_done(db, worker_plan, current)
            _return(db)
            delegated, current = _reject(db, delegated, f"Round {round_number + 1}")
            assert _owner(db, worker_plan, artifact_id) == current
    finally:
        db.close()


@pytest.mark.parametrize("how", ["registered", "result"])
def test_a_step_done_under_an_accepted_hand_over_takes_no_later_send_back(isolated_db, how):
    """The worker's next hand-over is other work, so sending that one back moves nothing of the first."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate one")
        step = _step(db, worker_plan, "Write one")
        artifact_id = _document(db, worker_plan, step, "one.md", how)
        _mark_done(db, worker_plan, step)
        _return(db)
        submit_review_evidence(delegated, db=db, actor_id="owner")
        _accept(db, delegated)
        before = _owner(db, worker_plan, artifact_id)
        assert before == (step if how == "result" else None)

        delegated = _hand_over(db, lead_plan, "Delegate two")
        _return(db, _step(db, worker_plan, "Write two"))
        _reject(db, delegated)

        assert _owner(db, worker_plan, artifact_id) == before
    finally:
        db.close()


def test_a_done_step_keeps_its_result_when_the_revise_step_is_closed(isolated_db):
    """Nothing carries the work on any more, so the done step owns its document as any done task does."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        step = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, step, "page.md", "result")
        _mark_done(db, worker_plan, step)
        _return(db)
        _revision, revise = _reject(db, delegated)

        closure.close_node(revise, reason="Stopped", actor_id=None, provenance="test", db=db)

        assert _owner(db, worker_plan, artifact_id) == step
    finally:
        db.close()


def test_steps_returned_together_share_the_one_revise_step(isolated_db):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the pages")
        first = _step(db, worker_plan, "Write one page")
        second = _step(db, worker_plan, "Write the other page")
        one = _document(db, worker_plan, first, "one.md", "registered")
        two = _document(db, worker_plan, second, "two.md", "result")
        _return(db, first, second)

        _revision, revise = _reject(db, delegated)

        assert _owner(db, worker_plan, one) == revise
        assert _owner(db, worker_plan, two) == revise
    finally:
        db.close()


def test_a_chain_may_mix_both_kinds_of_send_back(isolated_db):
    """The lead sends the step back, then a review in the worker's plan sends ``Revise:`` back."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        step = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, step, "page.md", "result")
        _return(db, step)
        _revision, revise = _reject(db, delegated)

        current = _send_back(db, revise, feedback="One more pass.")

        assert _owner(db, worker_plan, artifact_id) == current
    finally:
        db.close()


def test_two_tasks_of_one_worker_sent_back_with_the_same_words_keep_their_own(isolated_db):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        documents, revise_steps = [], []
        for name in ("one", "two"):
            delegated = _hand_over(db, lead_plan, f"Delegate {name}")
            step = _step(db, worker_plan, f"Write {name}")
            documents.append(_document(db, worker_plan, step, f"{name}.md", "registered"))
            _return(db, step)
            revision, revise = _reject(db, delegated, "Cover the rest.")
            revise_steps.append(revise)
            # A worker holds one open step of its lead at a time.
            _return(db, revise)
            _accept(db, revise)
            submit_review_evidence(revision, db=db, actor_id="owner")
            _accept(db, revision)

        assert revise_steps[0] != revise_steps[1]
        assert [_owner(db, worker_plan, d) for d in documents] == revise_steps
    finally:
        db.close()


def test_a_revision_handed_to_another_worker_takes_no_later_send_back(isolated_db):
    """A later send-back with the same words is other work, so nothing is guessed."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate one")
        step = _step(db, worker_plan, "Write one")
        artifact_id = _document(db, worker_plan, step, "one.md", "result")
        _return(db, step)
        revision, _revise = _reject(db, delegated, "Cover the rest.")
        mutations.replace_spawned_thread(revision, "other", db=db)
        db.commit()
        assert _owner(db, worker_plan, artifact_id) is None

        delegated = _hand_over(db, lead_plan, "Delegate two")
        step = _step(db, worker_plan, "Write two")
        _return(db, step)
        _reject(db, delegated, "Cover the rest.")

        assert _owner(db, worker_plan, artifact_id) is None
    finally:
        db.close()


@pytest.mark.parametrize("other_source", [False, True])
def test_a_closed_revise_step_leaves_the_document_to_the_next_source(isolated_db, other_source):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        step = _step(db, worker_plan, "Write the page")
        artifact_id = _document(db, worker_plan, step, "page.md", "registered")
        _return(db, step)
        _revision, revise = _reject(db, delegated)
        expected = None
        if other_source:
            expected = _step(db, worker_plan, "Ask about the page")
            artifact_links.link(
                expected, artifact_id, "attention", actor_id=None, provenance="test", db=db,
            )
            db.commit()
        closure.close_node(revise, reason="Stopped", actor_id=None, provenance="test", db=db)

        assert _owner(db, worker_plan, artifact_id) == expected
    finally:
        db.close()


def test_the_leads_document_for_a_delegated_step_follows_the_leads_revision(isolated_db):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Delegate the page")
        artifact_id = _register_for(db, lead_plan, delegated, "brief.md")
        step = _step(db, worker_plan, "Write the page")
        _return(db, step)

        revision, _revise = _reject(db, delegated)

        assert _owner(db, lead_plan, artifact_id) == revision
    finally:
        db.close()


def test_a_failed_reviews_own_steps_are_not_sent_back(isolated_db):
    """A reviewer whose verdict failed the work did its step: it is accepted and owns its document."""
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        delegated = _hand_over(db, lead_plan, "Review the page")
        step = _step(db, worker_plan, "Read the page")
        artifact_id = _document(db, worker_plan, step, "notes.md", "result")
        _return(db, step)

        rejection.reject_submission(
            delegated, feedback="It misses a case.", actor_id="worker",
            review_done_by="worker", db=db,
        )
        db.commit()

        assert service.get_node(step, db=db).state == "accepted"
        assert _owner(db, worker_plan, artifact_id) == step
    finally:
        db.close()


class _Recording:
    """A connection that keeps each statement it is asked to run."""

    def __init__(self, db):
        self.db, self.statements = db, []

    def __getattr__(self, name):
        return getattr(self.db, name)

    def execute(self, sql, params=()):
        self.statements.append((sql, params))
        return self.db.execute(sql, params)


def _sent_back_and_linked(db, lead_plan: str, worker_plan: str, rounds: int, links: int) -> list:
    """The statements run for a chain sent back ``rounds`` times, each sent-back task a result.

    The last ``Revise:`` step is closed, so every source is read and nothing owns
    the document. ``links`` further closed tasks take it as a result too.
    """
    delegated = _hand_over(db, lead_plan, "Delegate the page")
    current = _step(db, worker_plan, "Write the page")
    artifact_id = seed_document(db, "worker", name="page.md")
    for round_number in range(rounds):
        artifact_links.link(current, artifact_id, "result", actor_id=None, provenance="test", db=db)
        db.commit()
        _return(db, current)
        delegated, current = _reject(db, delegated, f"Round {round_number + 1}")
    closure.close_node(current, reason="Stopped", actor_id=None, provenance="test", db=db)
    for number in range(links):
        extra = _step(db, worker_plan, f"Extra {number}")
        artifact_links.link(extra, artifact_id, "result", actor_id=None, provenance="test", db=db)
        db.commit()
        closure.close_node(extra, reason="Stopped", actor_id=None, provenance="test", db=db)
    db.commit()
    recording = _Recording(db)
    assert comment_task_spot.owning_node(recording, worker_plan, artifact_id) is None
    return recording.statements


@pytest.mark.parametrize(("rounds", "links"), [(1, 0), (5, 0), (20, 0), (1, 99)])
def test_the_read_runs_the_same_statements_however_long_the_chain(isolated_db, rounds, links):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)

        # Three reads name the sources (none is registered), one tries the first,
        # one walks every chain and one says which of them are in the plan's work.
        assert len(_sent_back_and_linked(db, lead_plan, worker_plan, rounds, links)) == 6
    finally:
        db.close()


def test_the_usual_case_takes_three_statements(isolated_db):
    db = get_db()
    try:
        plan_id = _plan(db)
        step = _step(db, plan_id, "Write the page")
        artifact_id = _register_for(db, plan_id, step, "page.md")
        recording = _Recording(db)

        assert comment_task_spot.owning_node(recording, plan_id, artifact_id) is not None
        assert len(recording.statements) == 3
    finally:
        db.close()


def test_the_read_scans_no_table_that_grows(isolated_db):
    db = get_db()
    try:
        lead_plan, worker_plan = _delegation(db)
        for sql, params in _sent_back_and_linked(db, lead_plan, worker_plan, 2, 1):
            details = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
            # Only the given ids, their plans and the walks' own working rows may be scanned.
            scanned = {d.split()[1] for d in details if d.startswith("SCAN ")}
            assert scanned <= {"start", "json_each", "given", "walk", "handed", "up", "CONSTANT"}, (sql, details)
    finally:
        db.close()
