"""A wake to the run holding a page is named by the delivery it carries, never by a comment.

Main holds its page and is given each batch through the wake that carries it. A comment resolved and
re-opened arrives again in a later batch: that batch gets a wake of its own and is given to main only
once a turn takes that wake, never through the first comment's wake.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from doc_feedback_helpers import add_person_comment, batches, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comments, delivery_preference, feedback_batch_edits, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from plans import service
from plans.boundary import PlanActor, mutate
from prompts.plan_wakes import INTENT_INPUT_ANSWER_REPLY

OWNER = PlanActor("owner", "owner-token", None)
WAKES = "SELECT id,content,active_turn_id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:intent_input:%' ORDER BY rowid"


def _main_holds_its_page(db) -> tuple[str, str]:
    """Main holds the page and works its page task; the first comment is answered. (document, task)."""
    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    comment, _ = add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    task = str(node["id"])
    with write_transaction(db, scope="test_page_wake_identity_reply") as connection:
        comments.create(artifact_id, body="Done.", author="Owner", author_kind="agent", author_thread_id="owner",
                        parent_id=comment["id"], client_id=str(uuid.uuid4())[:12], db=connection)
    node = service._node_row(db, task)
    mutate(str(node["plan_id"]), "start", {"node_id": task, "expected_revision": node["revision"]},
           actor=OWNER, provenance="test.page_wake_identity", mutation_id=uuid.uuid4().hex, db=db)
    assert page_claims.holder(db, task)["holder"] == page_claims.MAIN
    return artifact_id, task


def _second_comment(db, artifact_id: str, *, taken_by: str | None) -> tuple[dict, dict]:
    """The person's comment C lands live on main; ``taken_by`` a turn that took its wake. (C, its wake)."""
    second, _ = add_person_comment(db, artifact_id)
    (wake,) = db.execute(WAKES).fetchall()
    if taken_by is not None:
        db.execute("UPDATE messages SET active_turn_id=? WHERE id=?", (taken_by, wake["id"]))
        db.commit()
    return second, wake


def _reopen(db, artifact_id: str, comment_id: str, *, with_edit: bool = False) -> str:
    """Resolve C, then the person re-opens it (with an edit to the page, when asked) in one batch,
    delivered at once. The re-open takes the lane the person's edits take, so both share a batch.
    Returns the batch id."""
    with write_transaction(db, scope="test_page_wake_identity_resolve") as connection:
        resolved = comments.update(comment_id, {"resolved": True}, db=connection)
    with write_transaction(db, scope="test_page_wake_identity_reopen") as connection:
        feedback_batch_edits.record_reopen(
            connection, resolved, user_id="owner-token", user_display="Sam",
            delivery_policy=delivery_preference.lane_for_thread_owner(connection, "owner"),
        )
        if with_edit:
            feedback_batch_edits.record_edit(
                connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
                author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
                path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
            )
    (batch_id,) = [str(row["id"]) for row in batches(db, state="open") if row["author_kind"] == "user"]
    deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def _batch(db, batch_id: str):
    return db.execute(
        "SELECT given_run,given_message_id,check_owed,edit_checked_at,item_count FROM doc_feedback_batches WHERE id=?",
        (batch_id,),
    ).fetchone()


def _given_to_main(db, batch_id: str) -> bool:
    from doceditor.feedback_answered import _GIVEN_TO_MAIN

    return bool(db.execute(f"SELECT {_GIVEN_TO_MAIN} FROM doc_feedback_batches b WHERE b.id=?", (batch_id,)).fetchone()[0])


def _turn_end(outcome: str) -> None:
    from automation.plan_liveness_terminal import on_thread_turn_complete
    from automation.turn_end_effects import _record_turn_end

    _record_turn_end(on_thread_turn_complete, "owner", {"outcome": outcome})


def test_a_reopen_while_the_first_wake_is_queued_gets_its_own_wake_and_both_are_delivered(isolated_db):
    db = get_db()
    try:
        artifact_id, task = _main_holds_its_page(db)
        second, first = _second_comment(db, artifact_id, taken_by=None)

        reopen = _reopen(db, artifact_id, second["id"])

        wakes = db.execute(WAKES).fetchall()
        assert [row["id"] for row in wakes] == [first["id"], f"plan-wake:intent_input:{task}:doc_comment:{reopen}"]
        for row in wakes:
            assert INTENT_INPUT_ANSWER_REPLY.format(comment_id=second["id"]) in row["content"]
            assert row["active_turn_id"] is None
        assert _batch(db, reopen)["given_message_id"] == wakes[1]["id"]
    finally:
        db.close()


def test_a_reopen_after_the_first_wake_was_taken_is_given_only_once_its_own_wake_is_taken(isolated_db):
    db = get_db()
    try:
        artifact_id, task = _main_holds_its_page(db)
        second, first = _second_comment(db, artifact_id, taken_by="turn-1")

        reopen = _reopen(db, artifact_id, second["id"])

        latest = db.execute(WAKES).fetchall()[-1]
        assert latest["id"] == f"plan-wake:intent_input:{task}:doc_comment:{reopen}" != first["id"]
        assert _batch(db, reopen)["given_message_id"] == latest["id"]
        assert not _given_to_main(db, reopen)
        db.execute("UPDATE messages SET active_turn_id='turn-2' WHERE id=?", (latest["id"],))
        db.commit()
        assert _given_to_main(db, reopen)
    finally:
        db.close()


def test_the_same_batches_handed_to_main_again_are_one_wake(isolated_db):
    from plans import public

    db = get_db()
    try:
        artifact_id, task = _main_holds_its_page(db)
        second, _first = _second_comment(db, artifact_id, taken_by=None)
        reopen = _reopen(db, artifact_id, second["id"])
        before = [row["id"] for row in db.execute(WAKES).fetchall()]
        rows = [db.execute("SELECT * FROM doc_feedback_batches WHERE id=?", (reopen,)).fetchone()]

        again = public.wake_page_holder(db, task, [(row, public.load_feedback_items(db, row)) for row in rows])
        db.commit()

        assert again == before[-1]
        assert [row["id"] for row in db.execute(WAKES).fetchall()] == before
    finally:
        db.close()


def test_a_mixed_reopen_and_edit_is_not_checked_by_a_clean_end_until_its_own_wake_is_taken(isolated_db):
    db = get_db()
    try:
        artifact_id, _task = _main_holds_its_page(db)
        second, _first = _second_comment(db, artifact_id, taken_by="turn-1")

        mixed = _reopen(db, artifact_id, second["id"], with_edit=True)
        assert _batch(db, mixed)["item_count"] == 2

        _turn_end("completed")
        row = _batch(db, mixed)
        assert (row["check_owed"], row["edit_checked_at"]) == (1, None)

        db.execute("UPDATE messages SET active_turn_id='turn-2' WHERE id=?", (_batch(db, mixed)["given_message_id"],))
        db.commit()
        _turn_end("completed")
        assert _batch(db, mixed)["edit_checked_at"] is not None
    finally:
        db.close()


def test_a_wake_with_nothing_to_show_writes_nothing_and_does_not_raise(isolated_db):
    from plans.feedback_wake import wake_page_holder

    db = get_db()
    try:
        _artifact, task = _main_holds_its_page(db)
        assert wake_page_holder(db, task, []) is None
        assert wake_page_holder(db, task, [({"id": "b", "recipient_id": "owner"}, [])]) is None
    finally:
        db.close()
