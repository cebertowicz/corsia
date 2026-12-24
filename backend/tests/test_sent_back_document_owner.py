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

import uuid

from doc_feedback_helpers import add_comment, add_person_comment, batches, seed_document, seed_thread
from doceditor import feedback_batches
from infra.database import get_db
from plans import archival, artifact_links, closure, comment_task_spot, related_work, rejection, service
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


def _bind(db, plan_id: str, node_id: str, external_id: str) -> str:
    """Register the document at ``external_id`` for one step, as that step's own turn does.

    The turn identity is what binds the registration to the step; the step is
    active and unselected, so the binding comes from the turn's own snapshot.
    Registering again for another step rebinds the one row.
    """
    turn_id = f"turn-{uuid.uuid4().hex[:8]}"
    name = external_id.rsplit("/", 1)[-1]
    # One turn is live per thread, so the previous one for this thread is over.
    db.execute("DELETE FROM active_turns WHERE thread_id='owner'")
    db.execute(
        """INSERT INTO active_turns
           (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,
            plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role)
           VALUES (?,?,0,'native/test','running','t0','boot',?,?,?,?,?)""",
        (
            turn_id, "owner", plan_id, node_id, f"attempt-{turn_id}",
            service._node_row(db, node_id)["commitment_id"], "execution",
        ),
    )
    db.commit()
    artifact = registry_models.register_artifact(
        integration="local", type="document", external_id=external_id,
        parent_thread_id="owner", title=name, path=external_id,
        retention="ephemeral", metadata={"zone": "workspace"},
        origin=RegistrationOrigin("owner", turn_id, "artifact_tool"), db=db,
    )
    db.commit()
    return str(artifact["id"])


def _register_for(db, plan_id: str, node_id: str, name: str) -> str:
    """Register one document for a step and return its identity."""
    return _bind(db, plan_id, node_id, f"/workspace/shared/{name}")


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