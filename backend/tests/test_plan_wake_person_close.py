"""The person's own close tells its executor which of the person's two outcomes it was.

Mark done and Won't do both settle a task the same way in the plan, and the
executor that raised it used to hear one sentence for either: the task "was
closed by another actor". That reads as a stranger taking the work, and it
hides the only thing the executor needs -- whether the work is finished, or
dropped and no longer worth doing.

So the wake names the person and the outcome, read from the settling
transition's own actor (``plans.boundary.is_user_audit_id``) and the task's
state. Every close that is not the person's keeps the sentence it had, because
for those the sentence is still true.
"""

from __future__ import annotations

import sqlite3
import uuid

from infra.schema import SCHEMA_SQL
from plans import closure, service
from plans.boundary import PlanActor, mutate

OWNER = PlanActor("owner", "user", "project")
PERSON = PlanActor(None, "user", "project", kind="user")
#: Another thread: an executor a close is reported to, and not the person's.
AGENT = PlanActor("worker", "user", "project")


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA_SQL)
    db.execute(
        "INSERT INTO projects (id,name,created_at,updated_at) "
        "VALUES ('project','Project','t','t')"
    )
    db.execute(
        """INSERT INTO threads (id,user_id,project_id,model,created_at,updated_at)
           VALUES ('owner','user','project','test/model','t','t')"""
    )
    db.execute(
        """INSERT INTO threads (id,user_id,project_id,model,created_at,updated_at)
           VALUES ('worker','user','project','test/model','t','t')"""
    )
    db.commit()
    return db


def _plan(db):
    """One plan with the task under test and a second task still open in it.

    A close wakes its executor only while the plan still has work to act on: a
    settled task in a plan with nothing else is true news and nothing to do
    about it, so no Turn is spent on it (``plans.wake_currency``).
    """
    plan = service.ensure_plan("thread", "owner", db=db)
    _task(db, plan.id, "Write the release note")
    return plan


def _task(db, plan_id: str, title: str):
    node = service.add_node(
        plan_id, kind="task", title=title,
        acceptance_criteria=f"{title} is proven", db=db,
    )
    db.commit()
    return node


def _settle(db, plan_id: str, node, operation: str, *, actor=PERSON, **params) -> dict:
    return mutate(
        plan_id, operation,
        {"node_id": node.id, "expected_revision": int(service._node_row(db, node.id)["revision"]), **params},
        actor=actor, provenance="test.person_close", mutation_id=uuid.uuid4().hex, db=db,
    ).result


def _closed_wakes(db, thread_id: str = "owner") -> list[sqlite3.Row]:
    return db.execute(
        "SELECT id,content,metadata FROM messages WHERE thread_id=? AND id LIKE 'plan-wake:task_closed:%' "
        "ORDER BY input_order",
        (thread_id,),
    ).fetchall()


def test_the_persons_mark_done_says_the_person_marked_it_done():
    db = _db()
    try:
        plan = _plan(db)
        task = _task(db, plan.id, "Renew the parking permit")

        _settle(db, plan.id, task, "mark_done")
        db.commit()

        wakes = _closed_wakes(db)
        assert len(wakes) == 1
        assert 'The person marked "Renew the parking permit" done.' in wakes[0]["content"]
        assert "closed by another actor" not in wakes[0]["content"]
    finally:
        db.close()


def test_the_persons_wont_do_says_so_and_carries_the_reason_they_gave():
    db = _db()
    try:
        plan = _plan(db)
        task = _task(db, plan.id, "Renew the parking permit")

        _settle(db, plan.id, task, "close_node", reason="The car is sold")
        db.commit()

        wakes = _closed_wakes(db)
        assert len(wakes) == 1
        assert 'The person chose Won\'t do on "Renew the parking permit".' in wakes[0]["content"]
        assert "closed by another actor" not in wakes[0]["content"]
        assert "The car is sold" in wakes[0]["content"]
    finally:
        db.close()


def test_the_persons_wont_do_with_no_reason_keeps_the_servers_default():
    db = _db()
    try:
        plan = _plan(db)
        task = _task(db, plan.id, "Renew the parking permit")

        _settle(db, plan.id, task, "close_node")
        db.commit()

        wakes = _closed_wakes(db)
        assert len(wakes) == 1
        assert 'The person chose Won\'t do on "Renew the parking permit".' in wakes[0]["content"]
        assert "Closed by the user" in wakes[0]["content"]
    finally:
        db.close()


def test_a_close_a_thread_wrote_keeps_the_sentence_it_had():
    """The same press by a thread is not the person's, and says so.

    A thread's own close wakes nobody at all -- an executor never hears its own
    close -- so this checks the fact the sentence is worded from, on a real
    transition this code wrote: whose word settled the task. For a thread the
    answer is no, and the sentence it earns is the one it has always had.
    """
    db = _db()
    try:
        plan = _plan(db)
        task = _task(db, plan.id, "Renew the parking permit")

        _settle(db, plan.id, task, "close_node", reason="Superseded", actor=OWNER)
        db.commit()

        row = service._node_row(db, task.id)
        assert closure.settled_by_person(db, row) is False
        assert closure.settled_line(db, row) == (
            '[CORSIA plan] Renew the parking permit was closed by another actor.'
        )
    finally:
        db.close()


def test_a_close_no_actor_wrote_is_not_the_persons():
    """The system observing the person is not the person's word.

    No mutation can be made without an actor, so this transition is written the
    way the code that observes a person's screen writes one, and the same
    question is asked.
    """
    db = _db()
    try:
        plan = _plan(db)
        task = _task(db, plan.id, "Renew the parking permit")
        service.transition_node(
            task.id, service.CLOSED, actor_id=None, provenance="test.person_close", db=db,
        )
        db.commit()

        row = service._node_row(db, task.id)
        assert closure.settled_by_person(db, row) is False
        assert closure.settled_line(db, row).endswith('was closed by another actor.')
    finally:
        db.close()

def _digest_lines(db, plan_id: str) -> list[str]:
    """What the plan's owner reads about it in its next update, in order."""
    return [
        str(row["summary"]) for row in db.execute(
            "SELECT summary FROM context_change_journal WHERE object_kind='plan' AND object_id=? ORDER BY rowid",
            (plan_id,),
        )
    ]


def test_the_last_tasks_close_starts_no_turn_and_the_next_update_says_which_it_was():
    """A plan whose only open work was the person's task: no wake, and the digest names the outcome.

    The wake is spent only while the plan has work to act on (``plans.wake_currency``).
    The owner still learns which of the two the person chose, from the line
    ``plans.user_steering.tell_owner`` leaves in its next update.
    """
    for operation, said in (("close_node", "closed"), ("mark_done", "marked done")):
        db = _db()
        try:
            plan = service.ensure_plan("thread", "owner", db=db)
            task = _task(db, plan.id, "Renew the parking permit")

            _settle(db, plan.id, task, operation)
            db.commit()

            assert _closed_wakes(db) == []
            lines = _digest_lines(db, plan.id)
            assert any(
                line.startswith(f'The user {said} task "Renew the parking permit"') for line in lines
            ), lines
        finally:
            db.close()
