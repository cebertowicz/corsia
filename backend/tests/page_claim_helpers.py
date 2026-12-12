"""Pages whose task a run of the agent holds, for the page-claim and side-run tests."""

from __future__ import annotations

from doc_feedback_helpers import add_comment, add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_batches, page_claims
from plan_execution_helpers import open_turn


def person_reply(db, artifact_id: str, root_id: str) -> dict:
    """The person's reply in a thread, delivered now as the due sweep does."""
    row, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Steve", parent_id=root_id)
    feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    return row


def busy_elsewhere(db) -> tuple[str, dict, dict]:
    """The owner holds another document's task; a comment on this document opens a task it doesn't hold."""
    seed_thread(db, "owner")
    add_person_comment(db, seed_document(db, "owner", name="Other"))
    artifact_id = seed_document(db, "owner")
    root, _ = add_person_comment(db, artifact_id)
    busy, page = feedback_nodes(db, "owner")
    return artifact_id, root, {"busy": dict(busy), "page": dict(page)}


def side_run_page(db) -> tuple[str, dict, str, str]:
    """A page a side run holds: the owner runs on unrelated work and the person replies.

    Returns the page's artifact id, the person's root comment, the page task's id and the run's fork id.
    The caller patches ``page_claims.start_side_run`` so no run starts.
    """
    artifact_id, root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
    db.commit()
    open_turn(db, "owner")
    person_reply(db, artifact_id, root["id"])
    return artifact_id, root, page, str(page_claims.holder(db, page)["fork_id"])
