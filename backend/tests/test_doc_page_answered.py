"""What a page task still owes its run: answered items, checked edits, and the finish they gate.

An item is answered when its recipient replies in its thread, resolves it, decides it or
acknowledges it. An edit is checked at the clean end of the run it was given to, and only that
run's edits. The main run is one run for edits whatever turn it is in; a live delivery to it
is a give only once one of its turns took the message. An agent can't mark its page task done or
send it for review while it owes either, judged by the main run, never by who holds the page.
"""

from __future__ import annotations

import dataclasses
import re
import uuid
from pathlib import Path

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comment_actions, comments, feedback_answered, feedback_batch_edits, feedback_batches
from doceditor.comment_state_updates import update_comment
from infra.database import get_db, write_transaction
from plans import service
from plans.boundary import PlanActor, mutate

OWNER = PlanActor("owner", "owner-token", None)
# The owner's main run, in its turn 1: a plan call's finish check is judged by the main run.
MAIN_T1 = dataclasses.replace(OWNER, turn_id="turn-1")
MAIN = feedback_answered.MAIN


def _page(db) -> tuple[str, dict, str]:
    """The owner's page task holding one comment from the person; returns (document, comment, task)."""
    seed_thread(db, "owner")
    seed_thread(db, "other", title="Editor")
    artifact_id = seed_document(db, "owner")
    comment, _ = add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    return artifact_id, comment, str(node["id"])


def _reply(db, artifact_id: str, parent_id: str, *, author_kind: str = "agent", thread_id: str | None = "owner") -> dict:
    with write_transaction(db, scope="test_page_answered_reply") as connection:
        return comments.create(
            artifact_id, body="Done, see the change.", author="Owner", author_kind=author_kind,
            author_thread_id=thread_id if author_kind == "agent" else None, parent_id=parent_id,
            client_id=str(uuid.uuid4())[:12], db=connection,
        )


def _answered(db, comment_id: str) -> list:
    return [row[0] for row in db.execute(
        "SELECT answered_at FROM doc_feedback_batch_items WHERE comment_id=?", (comment_id,))]


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_page_answered_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def _claim(db, node_id: str, *, holder: str = "fork", fork_id: str | None = "fork-1") -> None:
    """Hand the page to ``holder``, replacing the claim a delivery took for the free main run."""
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))
    db.execute(
        "INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at,blocked_by) VALUES (?,?,?,?,'t',?)",
        (node_id, "owner", holder, fork_id, "usage_limit" if holder == "blocked" else None),
    )
    db.commit()


def _finish(db, node_id: str, operation: str = "mark_done", *, actor: PlanActor = OWNER) -> dict:
    node = service._node_row(db, node_id)
    params = {"node_id": node_id, "expected_revision": node["revision"], "evidence": "Answered on the page."}
    if operation == "mark_done":
        params["verification_result"] = "passed"
    return mutate(
        str(node["plan_id"]), operation, params, actor=actor, provenance="test.page_answered",
        mutation_id=uuid.uuid4().hex, db=db,
    ).result


def _live_wake(db, batch_ids: list[str]) -> str:
    """A live delivery to the owner's main run: its queued message, given the batches, not yet taken."""
    from infra.input_admission import accept_thread_input

    message_id = f"plan-wake:test:{uuid.uuid4().hex[:8]}"
    accept_thread_input("owner", role="user", content="Sam edited the page.", intent="apply_now",
                        message_id=message_id, db=db)
    db.commit()
    feedback_answered.give(db, batch_ids, message_id=message_id)
    return message_id


def _take(db, message_id: str, turn_id: str) -> None:
    """The main run's turn takes the queued message, as ``assign_turn`` records it."""
    db.execute("UPDATE messages SET active_turn_id=? WHERE id=?", (turn_id, message_id))
    db.commit()


# --- answered -------------------------------------------------------------------------------


def test_the_recipients_reply_answers_its_thread_and_others_replies_do_not(isolated_db):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        assert _answered(db, comment["id"]) == [None]

        _reply(db, artifact_id, comment["id"], thread_id="other")
        _reply(db, artifact_id, comment["id"], author_kind="user")
        assert _answered(db, comment["id"]) == [None]
        assert [item["comment_id"] for item in feedback_answered.unanswered(db, node_id)] == [comment["id"]]

        _reply(db, artifact_id, comment["id"])
        assert _answered(db, comment["id"])[0] is not None
        assert feedback_answered.unanswered(db, node_id) == []
    finally:
        db.close()


def test_resolving_acknowledging_or_deciding_answers_the_thread(isolated_db):
    db = get_db()
    try:
        artifact_id, resolved, node_id = _page(db)
        acked, _ = add_person_comment(db, artifact_id)
        suggestion, _ = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam",
                                    replacement="better words")
        feedback_batches.deliver_person_comment(
            db, [row["id"] for row in db.execute("SELECT id FROM doc_feedback_batches WHERE state='open'")], artifact_id)
        assert all(_answered(db, c["id"]) == [None] for c in (resolved, acked, suggestion))

        with write_transaction(db, scope="test_page_answered_resolve") as connection:
            update_comment(connection, resolved["id"], {"resolved": True}, actor_thread_id="owner")
            update_comment(connection, acked["id"], {"acked": True}, actor_thread_id="owner")
            comment_actions.record_decision(
                suggestion["id"], decision="accept", decided_by="Owner", decided_by_thread_id="owner", db=connection)

        assert all(_answered(db, c["id"])[0] is not None for c in (resolved, acked, suggestion))
        assert feedback_answered.unanswered(db, node_id) == []
    finally:
        db.close()


def test_a_thread_the_person_resolved_is_not_owed_but_stays_unanswered(isolated_db):
    db = get_db()
    try:
        _, comment, node_id = _page(db)
        comments.update(comment["id"], {"resolved": True}, db=db)
        assert _answered(db, comment["id"]) == [None]
        assert feedback_answered.unanswered(db, node_id) == []
    finally:
        db.close()


def test_a_reply_after_a_decision_is_still_owed(isolated_db):
    """A decided suggestion that already had replies stays open; the person's next reply is a new question."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        suggestion, _ = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam",
                                    replacement="better words")
        feedback_batches.deliver_person_comment(
            db, [row["id"] for row in db.execute("SELECT id FROM doc_feedback_batches WHERE state='open'")], artifact_id)
        (node,) = feedback_nodes(db, "owner")
        _reply(db, artifact_id, suggestion["id"], thread_id="other")
        with write_transaction(db, scope="test_page_answered_decide") as connection:
            comment_actions.record_decision(
                suggestion["id"], decision="reject", decided_by="Sam", decided_by_thread_id=None, db=connection)
        later, _ = add_person_comment_reply(db, artifact_id, suggestion["id"])

        assert [item["comment_id"] for item in feedback_answered.unanswered(db, str(node["id"]))] == [later["id"]]
    finally:
        db.close()


def add_person_comment_reply(db, artifact_id: str, parent_id: str) -> tuple[dict, dict]:
    row, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam", parent_id=parent_id)
    if feedback["batch_ids"]:
        feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    return row, feedback


# --- given and checked edits ----------------------------------------------------------------


def test_only_the_releasing_runs_edits_are_marked_checked(isolated_db):
    db = get_db()
    try:
        artifact_id, _, node_id = _page(db)
        given = _person_edit(db, artifact_id)
        landed = _person_edit(db, artifact_id)
        other_run = _person_edit(db, artifact_id)
        comment_only = db.execute(
            "SELECT batch_id FROM doc_feedback_batch_items LIMIT 1").fetchone()[0]
        _claim(db, node_id)
        feedback_answered.give(db, [given, comment_only], run="fork-1")
        feedback_answered.give(db, [other_run], run="fork-0")

        assert feedback_answered.mark_edits_checked(db, node_id, "fork-1") == 1

        checked = {row["id"]: row["edit_checked_at"] for row in db.execute(
            "SELECT id,edit_checked_at FROM doc_feedback_batches WHERE delivered_node_id=?", (node_id,))}
        assert checked[given] is not None
        assert checked[landed] is None and checked[other_run] is None
        # A batch that held only comments has no edit to check.
        assert checked[comment_only] is None
        assert [edit["batch_id"] for edit in feedback_answered.unchecked_edits(db, node_id)] == [landed, other_run]
        assert [edit["batch_id"] for edit in feedback_answered.unchecked_edits(db, node_id, except_run="fork-0")] == [landed]
    finally:
        db.close()


def test_a_live_wake_no_main_turn_took_stays_unchecked_at_mains_clean_end(isolated_db):
    db = get_db()
    try:
        artifact_id, _, node_id = _page(db)
        edit = _person_edit(db, artifact_id)
        message_id = _live_wake(db, [edit])

        # A main turn ends cleanly before any turn took the wake: the edit was never in front of main.
        assert feedback_answered.mark_edits_checked(db, node_id, MAIN) == 0
        assert [e["batch_id"] for e in feedback_answered.unchecked_edits(db, node_id)] == [edit]

        # Any later main turn that takes it was given it: main is one run.
        _take(db, message_id, "turn-2")
        assert feedback_answered.mark_edits_checked(db, node_id, "fork-1") == 0
        assert feedback_answered.mark_edits_checked(db, node_id, MAIN) == 1
        assert feedback_answered.unchecked_edits(db, node_id) == []
    finally:
        db.close()


def test_main_letting_go_puts_only_its_unchecked_edits_back_to_open(isolated_db):
    """When main lets go of the page, the edits it never checked are given to no run again;
    a checked edit and a side run's edit stay as they are."""
    db = get_db()
    try:
        artifact_id, _, node_id = _page(db)
        by_name, by_message, checked, sides = (_person_edit(db, artifact_id) for _ in range(4))
        feedback_answered.give(db, [by_name, checked], run=MAIN)
        _take(db, _live_wake(db, [by_message]), "turn-1")
        feedback_answered.give(db, [sides], run="fork-1")
        db.execute("UPDATE doc_feedback_batches SET edit_checked_at='t' WHERE id=?", (checked,))

        assert feedback_answered.return_main_edits(db, node_id) == 2

        rows = {row["id"]: (row["given_run"], row["given_message_id"]) for row in db.execute(
            "SELECT id,given_run,given_message_id FROM doc_feedback_batches WHERE delivered_node_id=?", (node_id,))}
        assert rows[by_name] == rows[by_message] == (None, None)
        assert rows[checked] == (MAIN, None) and rows[sides] == ("fork-1", None)
        assert feedback_answered.mark_edits_checked(db, node_id, MAIN) == 0
    finally:
        db.close()


def test_give_records_only_delivered_batches(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam")
        (open_batch,) = [row["id"] for row in db.execute("SELECT id FROM doc_feedback_batches WHERE state='open'")]
        feedback_answered.give(db, [open_batch], run="fork-1")
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (open_batch,)).fetchone()[0] is None
    finally:
        db.close()


def test_an_upgrade_owes_no_check_for_edits_delivered_before_it_and_makes_up_no_check_time(isolated_db):
    """On the full schema: (a) an edit delivered before 223 keeps its delivery, has no check
    time, is not owed, not given and not counted checked; (b) one still waiting is owed once
    delivered and is given like any other; (c) its check after the upgrade carries a real time."""
    from infra.migration_222_to_223_page_claims import _DELIVERED_EDITS

    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        old = _person_edit(db, artifact_id)
        with write_transaction(db, scope="test_page_answered_waiting_edit") as connection:
            waiting = feedback_batch_edits.record_edit(
                connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
                author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
                path=Path("/workspace/shared/Design.md"), before=b"new\n", after=b"newer\n",
            )
        delivered_before = tuple(db.execute(
            "SELECT state, delivered_node_id, updated_at FROM doc_feedback_batches WHERE id=?", (old,)).fetchone())
        # The step's backfill over these rows as 222 left them (adding the column and running it
        # only once are covered on a 222 stand-in in test_migration_222_to_223_page_claims).
        db.execute(_DELIVERED_EDITS)
        db.commit()

        def batch(batch_id):
            return db.execute("SELECT * FROM doc_feedback_batches WHERE id=?", (batch_id,)).fetchone()

        # (a)
        assert tuple(batch(old)[key] for key in ("state", "delivered_node_id", "updated_at")) == delivered_before
        assert (batch(old)["check_owed"], batch(old)["edit_checked_at"]) == (0, None)
        assert feedback_answered.owed_at_finish(db, node_id, MAIN) == ([], [])
        feedback_answered.give(db, [old], run=MAIN)
        assert batch(old)["given_run"] is None
        assert feedback_answered.mark_edits_checked(db, node_id, MAIN) == 0
        assert batch(old)["edit_checked_at"] is None
        assert batch(waiting)["check_owed"] == 1
        db.commit()

        # (b)
        feedback_batches.deliver_person_comment(db, [waiting], artifact_id)
        assert [e["batch_id"] for e in feedback_answered.unchecked_edits(db, node_id)] == [waiting]
        with pytest.raises(service.PlanError):
            _finish(db, node_id, actor=MAIN_T1)
        feedback_answered.give(db, [waiting], run=MAIN)
        assert batch(waiting)["given_run"] == MAIN

        # (c)
        assert feedback_answered.mark_edits_checked(db, node_id, MAIN) == 1
        assert batch(waiting)["edit_checked_at"] is not None
        assert batch(old)["edit_checked_at"] is None
        _finish(db, node_id, actor=MAIN_T1)
        assert service._node_row(db, node_id)["state"] == "accepted"
    finally:
        db.close()


def test_give_takes_exactly_one_of_a_run_or_a_message():
    with pytest.raises(ValueError):
        feedback_answered.give(None, ["b"])
    with pytest.raises(ValueError):
        feedback_answered.give(None, ["b"], run="turn-1", message_id="m")


# --- the agent's finish ----------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["mark_done", "request_review"])
def test_an_agent_cannot_finish_its_page_task_while_a_comment_is_unanswered(isolated_db, operation):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)

        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id, operation)
        assert str(refused.value).startswith("This task can't be marked done or sent for review yet.")
        assert f"comment {comment['id']} on " in str(refused.value)

        _reply(db, artifact_id, comment["id"])
        _finish(db, node_id, operation)
        assert service._node_row(db, node_id)["state"] in {"accepted", "review_requested"}
    finally:
        db.close()


def test_the_refusal_names_each_comment_suggestion_and_unchecked_edit_whole(isolated_db):
    """The whole refusal, one line per kind: a comment, a suggestion's root, an edit not checked yet."""
    from plans.feedback_items import artifact_name

    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        suggestion, _ = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam",
                                    replacement="better words")
        feedback_batches.deliver_person_comment(
            db, [row["id"] for row in db.execute("SELECT id FROM doc_feedback_batches WHERE state='open'")], artifact_id)
        edit = _person_edit(db, artifact_id)
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        doc = artifact_name(db, artifact_id)

        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id, actor=MAIN_T1)
        assert str(refused.value) == (
            "This task can't be marked done or sent for review yet. It still holds:\n"
            f"- comment {comment['id']} on {doc}: \"Please check this point.\"\n"
            f"- suggestion {suggestion['id']} on {doc}: \"Please check this point.\"\n"
            f"- an edit on {doc}, not checked yet: you're given it when you next start this task\n"
            "Settle each comment: acknowledge it if it needs no answer, accept or reject its suggestion, or resolve "
            "it. Reply only when the reply tells them something they need (a question or a reason counts). "
            "Each edit not checked yet says what has to happen first. Then try again."
        )
    finally:
        db.close()


_FREED_BY = {
    "a side run has it": "a side run of yours has the page and is checking it",
    "a side run has the page": "it waits until the side run of yours that has the page ends",
    "blocked": ("a side run of yours stopped at a usage limit; set this task aside and start it again, "
                "or switch tasks, and you're given it then"),
    "in a message": "it's in a message for your next turn, and you're given it when that turn takes the message",
    "main, given nothing": "you're given it when you next start this task",
    "no run": "you're given it when you next start this task",
}


@pytest.mark.parametrize("state", list(_FREED_BY))
def test_each_edit_line_says_what_frees_it_for_each_claim_state(isolated_db, state):
    """The whole refusal for an edit alone, per claim state; the line is the only thing that changes."""
    from plans.feedback_items import artifact_name

    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        edit = _person_edit(db, artifact_id)
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        if state == "a side run has it":
            _claim(db, node_id)
            feedback_answered.give(db, [edit], run="fork-1")
        elif state == "a side run has the page":
            _claim(db, node_id)
        elif state == "blocked":
            _claim(db, node_id, holder="blocked", fork_id=None)
        elif state == "in a message":
            _claim(db, node_id, holder="main", fork_id=None)
            _live_wake(db, [edit])
        elif state == "main, given nothing":
            _claim(db, node_id, holder="main", fork_id=None)
        else:
            db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))
        db.commit()

        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id, actor=MAIN_T1)
        assert str(refused.value) == (
            "This task can't be marked done or sent for review yet. It still holds:\n"
            f"- an edit on {artifact_name(db, artifact_id)}, not checked yet: {_FREED_BY[state]}\n"
            "Each edit not checked yet says what has to happen first. Then try again."
        )
    finally:
        db.close()


def test_an_edit_not_given_to_main_refuses_and_one_given_to_main_does_not(isolated_db):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        edit = _person_edit(db, artifact_id)
        _claim(db, node_id, holder="main", fork_id=None)

        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id, actor=MAIN_T1)
        assert "- an edit on " in str(refused.value)
        assert "comment " not in str(refused.value).split("\n", 1)[1]

        feedback_answered.give(db, [edit], run="fork-0")
        with pytest.raises(service.PlanError):
            _finish(db, node_id, actor=MAIN_T1)

        # Given to main (taken at a break): any main turn may finish, whichever turn it is.
        feedback_answered.give(db, [edit], run=MAIN)
        _finish(db, node_id, actor=dataclasses.replace(OWNER, turn_id="turn-2"))
        assert service._node_row(db, node_id)["state"] == "accepted"
    finally:
        db.close()


def test_main_cannot_finish_on_a_side_runs_edit_until_that_run_releases_cleanly(isolated_db):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        edit = _person_edit(db, artifact_id)
        _claim(db, node_id, fork_id="fork-1")
        feedback_answered.give(db, [edit], run="fork-1")

        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id, actor=MAIN_T1)
        assert "- an edit on " in str(refused.value)

        # The side run's clean release checks the edit it was given; then main may finish.
        assert feedback_answered.mark_edits_checked(db, node_id, "fork-1") == 1
        _finish(db, node_id, actor=MAIN_T1)
        assert service._node_row(db, node_id)["state"] == "accepted"
    finally:
        db.close()


def test_a_live_wake_excuses_its_edit_only_once_a_main_turn_took_it(isolated_db):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        message_id = _live_wake(db, [_person_edit(db, artifact_id)])

        with pytest.raises(service.PlanError):
            _finish(db, node_id, actor=MAIN_T1)
        _take(db, message_id, "turn-1")
        _finish(db, node_id, actor=MAIN_T1)
        assert service._node_row(db, node_id)["state"] == "accepted"
    finally:
        db.close()


class _Recorded:
    """Passes each statement through to the database and keeps it with its parameters."""

    def __init__(self, db):
        self.db, self.statements = db, []

    def execute(self, sql, params=()):
        self.statements.append((sql, tuple(params)))
        return self.db.execute(sql, params)


def test_the_owed_read_finds_a_page_tasks_batches_by_index(isolated_db):
    db = get_db()
    try:
        artifact_id, _, node_id = _page(db)
        _person_edit(db, artifact_id)
        recorded = _Recorded(db)
        assert len(feedback_answered.owed_batches(recorded, node_id)) == 2
        # Its two reads, the comment items and the edits: each finds the batches by page task.
        assert len(recorded.statements) == 2
        for sql, params in recorded.statements:
            plan = " | ".join(str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", params))
            assert re.search(r"USING (COVERING )?INDEX idx_doc_feedback_batches_delivered_node\b", plan), plan
    finally:
        db.close()


# --- the break note's last line ---------------------------------------------------------------


def _all_answered(db, node_id: str) -> str | None:
    return feedback_answered.all_answered_line(db, node_id, doc="Design.md", task="Comments on Design.md")


def test_the_break_note_says_the_task_can_be_closed_only_when_nothing_is_owed(isolated_db):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        # One open item: no line.
        assert _all_answered(db, node_id) is None

        _reply(db, artifact_id, comment["id"])
        assert _all_answered(db, node_id) == (
            "Everything on Design.md is answered, so you can mark “Comments on Design.md” done now.")

        # One unchecked edit, given to a side run: no line for the main run.
        edit = _person_edit(db, artifact_id)
        feedback_answered.give(db, [edit], run="fork-1")
        assert _all_answered(db, node_id) is None
        feedback_answered.mark_edits_checked(db, node_id, "fork-1")
        assert _all_answered(db, node_id) is not None
    finally:
        db.close()


def test_closing_the_page_task_is_not_refused(isolated_db):
    db = get_db()
    try:
        _, _, node_id = _page(db)
        node = service._node_row(db, node_id)
        mutate(str(node["plan_id"]), "close_node",
               {"node_id": node_id, "expected_revision": node["revision"], "reason": "Not needed."},
               actor=OWNER, provenance="test.page_answered", mutation_id=uuid.uuid4().hex, db=db)
        assert service._node_row(db, node_id)["state"] == service.CLOSED
    finally:
        db.close()
