"""A person-comment task with an armed watch stays open with its note when its last attention clears."""

from doc_feedback_helpers import add_comment, seed_document, seed_thread
from doceditor.feedback_state import mark_thread_viewed
from infra.database import get_db, write_transaction
from plan_execution_helpers import agent_watch, armed_watch
from plans import person_comment_task, public


def test_an_armed_watch_keeps_the_comment_task_open_with_its_note(isolated_db):
    """The watch is its owner's to end: the last attention cleared notes the task instead of
    raising through the reconciliation, and the watch is left as it was armed."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact = seed_document(db, "owner", name="brief.md")
        root, _ = add_comment(db, artifact, author_kind="user", author_id=None)
        reply, _ = add_comment(db, artifact, author_id="owner", parent_id=root["id"])
        with write_transaction(db, scope="test_reconcile") as connection:
            task = person_comment_task.reconcile(connection, artifact)
        agent_watch(db, task)
        armed = dict(armed_watch(db, task))

        with write_transaction(db, scope="test_reconcile_watch") as connection:
            mark_thread_viewed(connection, "owner-token", artifact, root["id"], reply["id"])
            person_comment_task.reconcile(connection, artifact)

        node = public.get_node(task, db=db)
        assert node.state not in {"accepted", "closed"}
        assert node.description.count("The document has no remaining comment attention.") == 1

        with write_transaction(db, scope="test_reconcile_watch_again") as connection:
            person_comment_task.reconcile(connection, artifact)

        node = public.get_node(task, db=db)
        assert node.state not in {"accepted", "closed"}
        assert node.description.count("The document has no remaining comment attention.") == 1
        assert dict(armed_watch(db, task)) == armed
    finally:
        db.close()
