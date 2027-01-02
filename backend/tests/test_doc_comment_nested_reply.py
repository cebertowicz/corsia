"""Document-comment replies are stored exactly one level below their thread root."""

from __future__ import annotations


from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor import comments, feedback_comments, feedback_state
from infra.database import get_db


def _thread(db):
    seed_thread(db, "owner")
    db.execute("UPDATE threads SET user_id='reader-user' WHERE id='owner'")
    artifact_id = seed_document(db, "owner")
    root, _ = add_comment(db, artifact_id, author_kind="user", author="Reader")
    reply, _ = add_comment(db, artifact_id, author_kind="user", author="Reader", parent_id=root["id"])
    return artifact_id, root, reply


def test_reply_to_a_reply_is_stored_on_the_thread_root_and_listed(isolated_db):
    db = get_db()
    try:
        artifact_id, root, reply = _thread(db)
        nested, _ = add_comment(db, artifact_id, author_id="owner", author="Owner", parent_id=reply["id"])
        threads = comments.list_for_artifact(artifact_id, db=db)
    finally:
        db.close()

    assert nested["parent_id"] == root["id"]
    assert [[r["id"] for r in thread["replies"]] for thread in threads] == [[reply["id"], nested["id"]]]


def test_reply_to_a_reply_notifies_the_root_comment_author(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        root, _ = add_comment(db, artifact_id, author_id="root-author", author="Root author")
        reply, _ = add_comment(db, artifact_id, author_id="middle-author", author="Middle author", parent_id=root["id"])
        nested, _ = add_comment(db, artifact_id, author_id="reply-author", author="Reply author", parent_id=reply["id"])
        recipients = feedback_comments.recipients(db, nested)
    finally:
        db.close()

    assert nested["parent_id"] == root["id"]
    assert recipients == ("middle-author", "owner", "root-author")


def test_a_reply_to_a_reply_is_reported_as_new_on_its_root_thread(isolated_db):
    db = get_db()
    try:
        artifact_id, root, reply = _thread(db)
        nested, _ = add_comment(db, artifact_id, author_id="owner", author="Owner", parent_id=reply["id"])
        threads = comments.list_for_artifact(artifact_id, db=db)
        feedback_state.annotate_thread_attention(db, "reader-user", artifact_id, threads)
    finally:
        db.close()

    assert nested["parent_id"] == root["id"]
    assert threads[0]["new_reply_ids"] == [nested["id"]]
