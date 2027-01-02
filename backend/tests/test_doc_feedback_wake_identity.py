"""A page wake is named by the delivery it carries, never by a comment.

A comment can arrive twice on the same task: resolved, then re-opened into a later batch. Each
delivery is its own wake, so the second one is never folded into the first; the same delivery
handed over again is still one wake.
"""

from __future__ import annotations

from doc_feedback_helpers import add_person_comment, batches, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comments, feedback_batch_edits, feedback_batches
from infra.database import get_db, write_transaction
from plans.feedback_nodes import create_feedback_node
from prompts.plan_wakes import INTENT_INPUT_ANSWER_REPLY

WAKES = "SELECT id,content,active_turn_id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:intent_input:%' ORDER BY rowid"


def _working_with_a_second_comment(db) -> tuple[str, dict, str]:
    """The owner works the page task; a second comment C joins it with a wake. Returns (document, C, task)."""
    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (task,) = feedback_nodes(db, "owner")
    second, _ = add_person_comment(db, artifact_id)
    assert [node["id"] for node in feedback_nodes(db, "owner")] == [task["id"]]
    return artifact_id, second, str(task["id"])


def _reopen(db, artifact_id: str, comment_id: str) -> str:
    """Resolve C, then the person re-opens it; the re-open is delivered at once. Returns its batch id."""
    with write_transaction(db, scope="test_wake_identity_resolve") as connection:
        resolved = comments.update(comment_id, {"resolved": True}, db=connection)
    with write_transaction(db, scope="test_wake_identity_reopen") as connection:
        feedback_batch_edits.record_reopen(
            connection, resolved, user_id="owner-token", user_display="Sam",
            delivery_policy=feedback_batches.DOCUMENT_HELD,
        )
    batch_id = next(str(row["id"]) for row in batches(db, state="open") if row["author_kind"] == "user")
    deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def test_a_reopened_comment_whose_first_wake_is_still_queued_gets_its_own_wake(isolated_db):
    db = get_db()
    try:
        artifact_id, second, task = _working_with_a_second_comment(db)
        (first,) = db.execute(WAKES).fetchall()

        reopen = _reopen(db, artifact_id, second["id"])

        wakes = db.execute(WAKES).fetchall()
        assert [row["id"] for row in wakes] == [first["id"], f"plan-wake:intent_input:{task}:doc_comment:{reopen}"]
        # Each wake names the comment it carries, so both reach the owner.
        for row in wakes:
            assert INTENT_INPUT_ANSWER_REPLY.format(comment_id=second["id"]) in row["content"]
            assert row["active_turn_id"] is None
    finally:
        db.close()


def test_a_reopened_comment_whose_first_wake_was_taken_gets_a_new_wake_still_to_take(isolated_db):
    db = get_db()
    try:
        artifact_id, second, task = _working_with_a_second_comment(db)
        (first,) = db.execute(WAKES).fetchall()
        db.execute("UPDATE messages SET active_turn_id='turn-1' WHERE id=?", (first["id"],))
        db.commit()

        reopen = _reopen(db, artifact_id, second["id"])

        latest = db.execute(WAKES).fetchall()[-1]
        assert latest["id"] == f"plan-wake:intent_input:{task}:doc_comment:{reopen}"
        assert latest["active_turn_id"] is None
    finally:
        db.close()


def test_the_same_delivery_handed_over_again_is_one_wake(isolated_db):
    db = get_db()
    try:
        artifact_id, second, task = _working_with_a_second_comment(db)
        reopen = _reopen(db, artifact_id, second["id"])
        before = [row["id"] for row in db.execute(WAKES).fetchall()]

        again = create_feedback_node(db, "owner", db.execute(
            "SELECT * FROM doc_feedback_batches WHERE id=?", (reopen,)).fetchone())
        db.commit()

        assert again.node_id == task
        assert [row["id"] for row in db.execute(WAKES).fetchall()] == before
    finally:
        db.close()


def test_a_wake_key_is_its_batch_or_a_prefixed_digest_of_its_sorted_batches():
    from plans.feedback_items import wake_key

    assert wake_key(["b-1"]) == "b-1"
    several = wake_key(["b-2", "b-1"])
    assert several == wake_key(["b-1", "b-2"])
    assert several.startswith("batches-") and len(several) == len("batches-") + 16
    assert several != wake_key(["b-1", "b-3"])
