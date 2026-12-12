"""Page rule 1: every recipient keeps one open task per page, and everything new joins it."""

from __future__ import annotations

from pathlib import Path

from doc_feedback_helpers import add_comment, add_person_comment, batches, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_batch_edits, feedback_batches
from infra.database import get_db, write_transaction
from plan_blocked_wait_helpers import wait_on
from plans import service
from plans.feedback_nodes import USER_EDIT_FRAMING


def _agent_comment(db, artifact_id: str, *, author_id: str = "author", author: str = "Reviewer", **comment) -> dict:
    row, _ = add_comment(db, artifact_id, author_id=author_id, author=author, **comment)
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    return row


def _edit(db, artifact_id: str, *, author_kind: str = "agent") -> None:
    person = author_kind == "user"
    with write_transaction(db, scope="test_page_task_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind=author_kind,
            author_id=feedback_batches.USER_AUTHOR_ID if person else "author",
            actor_display="Steve" if person else "Reviewer",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    if person:
        feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
    else:
        feedback_batches.close_batch(db, batch_id, "quiet")


def _page_nodes(db, thread_id: str, artifact_id: str) -> list[str]:
    return [
        str(row["node_id"]) for row in db.execute(
            "SELECT DISTINCT b.delivered_node_id AS node_id FROM doc_feedback_batches b "
            "WHERE b.artifact_id=? AND b.recipient_id=? AND b.delivered_node_id IS NOT NULL",
            (artifact_id, thread_id),
        ).fetchall()
    ]


def test_an_edit_then_a_comment_share_one_task(isolated_db):
    """Was: an edit-only batch never joined, so the comment after it opened a second task."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _edit(db, artifact_id)
        (task,) = feedback_nodes(db, "owner")

        comment = _agent_comment(db, artifact_id)

        assert [node["id"] for node in feedback_nodes(db, "owner")] == [task["id"]]
        assert f"Comment {comment['id']}" in service.get_node(task["id"], db=db).description
    finally:
        db.close()


def test_a_comment_then_an_edit_share_one_task_and_the_edit_says_it_is_applied(isolated_db):
    """Was: an edit opened its own task. A joined edit keeps its 'already applied' framing."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, artifact_id)
        (task,) = feedback_nodes(db, "owner")

        _edit(db, artifact_id, author_kind="user")

        assert [node["id"] for node in feedback_nodes(db, "owner")] == [task["id"]]
        assert USER_EDIT_FRAMING in service.get_node(task["id"], db=db).description
    finally:
        db.close()


def test_replies_from_two_agents_on_one_thread_share_one_task(isolated_db):
    """Was: the reply join matched on author, so a second agent's reply opened its own task."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        seed_thread(db, "second", title="Editor")
        artifact_id = seed_document(db, "owner")
        root = _agent_comment(db, artifact_id)

        first = _agent_comment(db, artifact_id, parent_id=root["id"])
        second = _agent_comment(db, artifact_id, author_id="second", author="Editor", parent_id=root["id"])

        (task,) = feedback_nodes(db, "owner")
        description = service.get_node(task["id"], db=db).description
        assert f"Comment {first['id']}" in description and f"Comment {second['id']}" in description
    finally:
        db.close()


def test_a_mixed_batch_of_a_comment_and_a_reply_joins(isolated_db):
    """Was: a batch mixing new comments and replies never joined."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        root = _agent_comment(db, artifact_id)
        add_comment(db, artifact_id, author_id="author", author="Reviewer")
        add_comment(db, artifact_id, author_id="author", author="Reviewer", parent_id=root["id"])
        (open_batch,) = batches(db, state="open")

        feedback_batches.close_batch(db, open_batch["id"], "quiet")

        assert len(feedback_nodes(db, "owner")) == 1
    finally:
        db.close()


def test_each_recipient_keeps_its_own_one_task(isolated_db):
    """The owner and an agent already in the comment thread each end with one task for the page."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        root = _agent_comment(db, artifact_id)

        for _ in range(3):
            row, feedback = add_comment(
                db, artifact_id, author_kind="user", author_id=None, author="Steve", parent_id=root["id"],
            )
            feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)

        assert len(_page_nodes(db, "owner", artifact_id)) == 1
        assert len(_page_nodes(db, "author", artifact_id)) == 1
        owner_plan = service.ensure_plan("thread", "owner", db=db).id
        author_plan = service.ensure_plan("thread", "author", db=db).id
        assert service.get_node(_page_nodes(db, "owner", artifact_id)[0], db=db).plan_id == owner_plan
        assert service.get_node(_page_nodes(db, "author", artifact_id)[0], db=db).plan_id == author_plan
    finally:
        db.close()


def test_a_joined_task_keeps_its_armed_wait(isolated_db):
    """A join leaves every other wait as it was: the armed watch is still there, unchanged."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _agent_comment(db, artifact_id)
        (task,) = feedback_nodes(db, "owner")
        wait_on(db, task["id"], reason="Waiting on a worker")
        db.commit()
        armed = [dict(row) for row in db.execute(
            "SELECT * FROM expected_event_watches WHERE plan_node_id=?", (task["id"],),
        ).fetchall()]
        assert armed

        comment = _agent_comment(db, artifact_id)

        assert [node["id"] for node in feedback_nodes(db, "owner")] == [task["id"]]
        assert f"Comment {comment['id']}" in service.get_node(task["id"], db=db).description
        assert [dict(row) for row in db.execute(
            "SELECT * FROM expected_event_watches WHERE plan_node_id=?", (task["id"],),
        ).fetchall()] == armed
    finally:
        db.close()


def test_a_task_awaiting_review_takes_the_comment_and_keeps_its_state(isolated_db):
    """O8: every open state joins, review_requested included, and the join never changes the state."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _agent_comment(db, artifact_id)
        (task,) = feedback_nodes(db, "owner")
        service.transition_node(task["id"], "review_requested", actor_id=None, provenance="test", db=db)
        db.commit()

        comment = _agent_comment(db, artifact_id)

        assert [node["id"] for node in feedback_nodes(db, "owner")] == [task["id"]]
        joined = service.get_node(task["id"], db=db)
        assert f"Comment {comment['id']}" in joined.description
        assert joined.state == "review_requested"
    finally:
        db.close()


def test_a_finished_task_is_not_joined(isolated_db):
    """Only an open task is the page's task: after it closes, the next comment opens a new one."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _agent_comment(db, artifact_id)
        (task,) = feedback_nodes(db, "owner")
        service.transition_node(task["id"], "closed", actor_id=None, provenance="test", db=db)
        db.commit()

        _agent_comment(db, artifact_id)

        nodes = feedback_nodes(db, "owner")
        assert len(nodes) == 2 and nodes[1]["id"] != task["id"]
    finally:
        db.close()
