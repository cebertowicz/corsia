"""What the person decides while an agent is paused reaches it whole (#4487).

Pause contract rule 2: what arrives during a pause starts no Turn and is not
lost. The answer to a review leaves nothing in the plan that says what the person
decided or wrote, so the agent's next Turn has to carry it. Every case answers
through the writer the person's own press uses, never a hand-made input.
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from doc_feedback_helpers import add_comment, seed_document
from test_paused_agent_wakes import THREAD, _digest, _named, agent  # noqa: F401

#: Longer than any line cut, with its last words at the very end.
NOTE = "Use the blue cover. " * 60 + "And call the printer before Friday."


class Review:
    """One task of the agent's plan, waiting on the person to read a document."""

    def __init__(self, db: sqlite3.Connection, *, only_task: bool = False) -> None:
        import plans.service as service

        self.db = db
        self.user = db.execute("SELECT user_id FROM threads WHERE id=?", (THREAD,)).fetchone()[0]
        self.plan_id = service.ensure_plan("thread", THREAD, db=db).id
        self.node_id = self._task("Print the flyer")
        if not only_task:
            self._task("Book the hall")
        self.document = seed_document(db, THREAD, name="flyer.md")
        db.commit()
        self.act("block_node", thread=THREAD, reason_key="review", reason="Review it",
                 owner_kind="user", ask_artifact_id=self.document)

    def _task(self, title: str) -> str:
        import plans.service as service

        return service.add_node(self.plan_id, kind="task", title=title,
                                acceptance_criteria=title, db=self.db).id

    def act(self, operation: str, *, thread: str | None = None, **params) -> None:
        """Change the reviewed task, as the person unless a thread is named."""
        import plans.service as service
        from plans.boundary import PlanActor, mutate

        actor = PlanActor(thread, self.user, None, kind="thread" if thread else "user")
        revision = service._node_row(self.db, self.node_id)["revision"]
        mutate(self.plan_id, operation,
               {"node_id": self.node_id, "expected_revision": revision, **params},
               actor=actor, provenance="test.paused_answers",
               mutation_id=uuid.uuid4().hex, db=self.db)
        self.db.commit()

    def answer(self, verdict: str, note: str | None = None) -> None:
        from registry import attention

        attention.clear_attention(self.document, outcome="answer", verdict=verdict,
                                  note=note, db=self.db, by_person=True)
        self.db.commit()

    def line(self, verdict: str, note: str | None = None) -> str:
        """The sentence a running agent gets for this answer."""
        said = f" User answer: {note}." if note else ""
        return (f'The user answered "flyer.md" for task "Print the flyer" (node {self.node_id}).'
                f" Verdict: {verdict}.{said} Other holds remain: no.")


def _next_turn(agent, resumed: bool):  # noqa: F811
    """No Turn starts during the pause; return what the person's next message brings."""
    assert agent.start() is None
    if resumed:
        agent.change("resume")
    return agent.say("hello")


@pytest.mark.parametrize("resumed", [False, True], ids=["still_paused", "resumed"])
@pytest.mark.parametrize(("verdict", "words"), [
    ("approved", "approved"), ("changes_requested", "changes requested"),
])
@pytest.mark.parametrize("only_task", [False, True], ids=["other_work", "only_task"])
def test_a_review_answered_during_a_pause_keeps_its_verdict_and_whole_note(
    agent, main_db, verdict, words, only_task, resumed,  # noqa: F811
) -> None:
    review = Review(main_db, only_task=only_task)
    agent.change("pause")
    review.answer(verdict, NOTE)

    items = _next_turn(agent, resumed)

    assert _named(items) == ["hello"]
    assert f"Arrived while paused: {review.line(words, NOTE)}" in _digest(items)


@pytest.mark.parametrize("resumed", [False, True], ids=["still_paused", "resumed"])
def test_changes_requested_by_a_comment_keeps_its_verdict(
    agent, main_db, resumed,  # noqa: F811
) -> None:
    review = Review(main_db)
    agent.change("pause")
    add_comment(main_db, review.document, author_kind="user", author="Person", author_id=None)
    review.answer("changes_requested")

    items = _next_turn(agent, resumed)

    assert f"Arrived while paused: {review.line('changes requested')}" in _digest(items)


def test_an_answer_still_queued_when_the_pause_lands_is_kept(agent, main_db) -> None:  # noqa: F811
    review = Review(main_db)
    review.answer("changes_requested", NOTE)
    agent.change("pause")

    items = _next_turn(agent, resumed=True)

    assert f"Arrived while paused: {review.line('changes requested', NOTE)}" in _digest(items)


def test_the_persons_own_message_brings_an_answer_that_was_not_set_aside(
    agent, main_db,  # noqa: F811
) -> None:
    review = Review(main_db)
    agent.change("pause")
    review.answer("approved", NOTE)

    items = agent.say("hello")

    assert [review.line("approved", NOTE) in item.content for item in items].count(True) == 1


@pytest.mark.parametrize("resumed", [False, True], ids=["still_paused", "resumed"])
@pytest.mark.parametrize("only_task", [False, True], ids=["other_work", "only_task"])
def test_a_task_the_person_drops_during_a_pause_is_named_once(
    agent, main_db, only_task, resumed,  # noqa: F811
) -> None:
    review = Review(main_db, only_task=only_task)
    agent.change("pause")
    review.act("close_node", reason="No longer needed")

    digest = _digest(_next_turn(agent, resumed))

    assert digest.count(
        'The user closed task "Print the flyer" (No longer needed): do not work it.') == 1


@pytest.mark.parametrize("before", [False, True], ids=["during_the_pause", "queued_before_it"])
@pytest.mark.parametrize(("operation", "says"), [
    ("mark_done", 'The user marked done task "Plug in the drive"'),
    ("close_node", 'The user closed task "Plug in the drive"'),
])
@pytest.mark.parametrize("resumed", [False, True], ids=["still_paused", "resumed"])
def test_a_task_of_the_persons_own_that_they_settle_is_told(
    agent, main_db, operation, says, before, resumed,  # noqa: F811
) -> None:
    """A task an agent put on the person: how it ended is the agent's to hear."""
    import plans.service as service

    review = Review(main_db)
    review.node_id = service.add_node(
        review.plan_id, kind="task", title="Plug in the drive", assignee="user",
        acceptance_criteria="Plugged in", db=main_db).id
    main_db.commit()
    if before:
        review.act(operation)
    agent.change("pause")
    if not before:
        review.act(operation)

    digest = _digest(_next_turn(agent, resumed))

    assert digest.count(says) == 1, digest


@pytest.mark.parametrize(("owner_kind", "owner_id"), [
    ("thread", "someone-else"), ("project_scope", "project"),
])
def test_a_paused_plans_news_never_starts_a_thread_that_is_not_its_agent(
    main_db, agent, owner_kind, owner_id,  # noqa: F811
) -> None:
    """A plan's pause holds only its own agent, so nobody else is sent its news."""
    from plans import plan_wake, wake_currency

    review = Review(main_db)
    agent.change("pause")
    condition = wake_currency.condition(
        plan_id=review.plan_id, kind=plan_wake.ASK_RELEASED,
        subject_id=review.node_id, revision=1,
    )
    assert wake_currency.is_current(THREAD, condition, db=main_db)

    main_db.execute("UPDATE plans SET owner_kind=?, owner_id=? WHERE id=?",
                    (owner_kind, owner_id, review.plan_id))
    assert not wake_currency.is_current(THREAD, condition, db=main_db)


@pytest.mark.parametrize("roster_changed", [False, True], ids=["documents", "documents_and_roster"])
def test_an_answer_is_not_pushed_out_by_a_busy_document(
    agent, main_db, roster_changed,  # noqa: F811
) -> None:
    """More changes than a digest holds arrive after the answer and before the next Turn."""
    from infra.passive_changes import append_change
    from infra.passive_digest import DETAIL_LIMIT
    from infra.passive_relevant import agent_roster_scope_id

    review = Review(main_db)
    agent.change("pause")
    review.answer("approved", NOTE)
    assert agent.start() is None
    if roster_changed:
        project = main_db.execute(
            "SELECT project_id FROM threads WHERE id=?", (THREAD,)).fetchone()[0]
        append_change(main_db, object_kind="agent_roster", change_kind="updated",
                      object_id=agent_roster_scope_id(review.user, project), summary="Roster changed")
    for index in range(DETAIL_LIMIT + 1):
        append_change(main_db, object_kind="artifact", object_id=review.document,
                      change_kind="updated", summary=f"Edit {index}")

    [*_, digest] = [item.content for item in agent.say("hello")
                    if item.message_id.startswith("context-digest:")]

    assert digest.count(f"Arrived while paused: {review.line('approved', NOTE)}") == 1
    assert f"Edit {DETAIL_LIMIT}" in digest
    assert ("Agent responsibility map" in digest) is roster_changed
