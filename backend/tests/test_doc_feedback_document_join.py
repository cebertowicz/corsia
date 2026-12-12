"""Everything new on a page joins the recipient's one open task for that page.

Fixtures keep the owner busy with a task for another document, so the page's own
task is still queued when the case starts.
"""

from __future__ import annotations

from pathlib import Path

from doc_feedback_helpers import add_comment, add_person_comment, batches, feedback_nodes, seed_document, seed_thread
from doceditor import comment_actions, comments, feedback_batch_edits, feedback_batches
from infra.database import get_db, write_transaction
from plans import holds, mutations, service
from plans.feedback_nodes import AGENT_FRAMING, COMMENT_ACCEPTANCE, EDIT_ACCEPTANCE, USER_FRAMING
from tests.plan_writer_authorizer import raw_plan_seed

_HANDED = "SELECT 1 FROM plan_node_attempts WHERE node_id=?"


def _agent_comment(db, artifact_id: str, author_id: str = "author", author: str = "Reviewer", **comment) -> dict:
    row, _ = add_comment(db, artifact_id, author_id=author_id, author=author, **comment)
    feedback_batches.close_batch(db, batches(db, state="open")[0]["id"], "quiet")
    return row


def _busy(db) -> str:
    """Keep the owner busy with a task for another document; returns that document."""
    other = seed_document(db, "owner")
    _agent_comment(db, other)
    return other


def _queued_document(db) -> tuple[str, dict, dict]:
    """A document whose task waits while its owner is busy with another document's task."""
    seed_thread(db, "owner")
    seed_thread(db, "author", title="Reviewer")
    seed_thread(db, "second", title="Editor")
    artifact_id = seed_document(db, "owner")
    _busy(db)
    queued_comment = _agent_comment(db, artifact_id)
    busy, queued = feedback_nodes(db, "owner")
    assert db.execute(_HANDED, (busy["id"],)).fetchone() is not None
    assert db.execute(_HANDED, (queued["id"],)).fetchone() is None
    return artifact_id, queued_comment, queued


def test_comments_before_the_owner_starts_share_one_task_that_settles_with_the_last(isolated_db):
    db = get_db()
    try:
        artifact_id, second, queued = _queued_document(db)

        third = _agent_comment(db, artifact_id)

        assert [node["id"] for node in feedback_nodes(db, "owner")][1:] == [queued["id"]]
        joined = service.get_node(queued["id"], db=db)
        assert f"Comment {third['id']}" in joined.description
        assert joined.description.startswith(queued["description"])
        assert "left 2 comments on" in joined.title

        with write_transaction(db, scope="test_document_join_settlement") as connection:
            comment_actions.record_decision(
                second["id"], decision="accept", decided_by="Robin", decided_by_thread_id=None, db=connection,
            )
        comments.update(second["id"], {"resolved": True}, db=db)
        assert service.get_node(queued["id"], db=db).state != "accepted"

        comments.update(third["id"], {"resolved": True}, db=db)
        assert service.get_node(queued["id"], db=db).state == "accepted"
    finally:
        db.close()


def test_person_comments_before_the_owner_starts_share_one_task_with_restated_intent(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, seed_document(db, "owner"))
        add_person_comment(db, artifact_id)
        _, queued = feedback_nodes(db, "owner")

        third, _ = add_person_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert f"Comment {third['id']}" in joined.description
        assert joined.intent == queued["intent"].replace("1 comment on", "2 comments on")
        assert "2 comments on" in joined.title
    finally:
        db.close()


def test_comment_after_the_task_was_handed_joins_it_and_reaches_its_owner(isolated_db):
    """A started task no longer turns new comments away (was: its own task)."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, artifact_id)
        (first,) = feedback_nodes(db, "owner")
        assert db.execute(_HANDED, (first["id"],)).fetchone() is not None

        later, _ = add_person_comment(db, artifact_id)

        assert [node["id"] for node in feedback_nodes(db, "owner")] == [first["id"]]
        joined = service.get_node(first["id"], db=db)
        assert joined.description.startswith(first["description"])
        assert f"Comment {later['id']}" in joined.description
        assert db.execute(
            "SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:intent_input:%'",
        ).fetchone()[0] == 1
    finally:
        db.close()


def test_comment_joins_a_waiting_task_and_leaves_its_wait(isolated_db):
    """A waiting task takes the comment and keeps its hold (was: its own task)."""
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)
        holds.pause(
            queued["id"], "test", expected_revision=queued["revision"], actor_id="owner",
            provenance="test", db=db,
        )
        db.commit()
        held = db.execute("SELECT * FROM plan_node_holds WHERE node_id=?", (queued["id"],)).fetchall()
        assert held

        comment = _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        assert f"Comment {comment['id']}" in service.get_node(queued["id"], db=db).description
        after = db.execute("SELECT * FROM plan_node_holds WHERE node_id=?", (queued["id"],)).fetchall()
        assert [dict(row) for row in after] == [dict(row) for row in held]
    finally:
        db.close()


def test_comment_on_another_document_gets_its_own_task(isolated_db):
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)
        other = seed_document(db, "owner")

        elsewhere = _agent_comment(db, other)

        nodes = feedback_nodes(db, "owner")
        assert len(nodes) == 3 and nodes[2]["id"] != queued["id"]
        assert service.get_node(queued["id"], db=db).description == queued["description"]
        assert f"Comment {elsewhere['id']}" in service.get_node(nodes[2]["id"], db=db).description
        assert artifact_id != other
    finally:
        db.close()


def test_comments_from_two_authors_give_a_title_that_names_both(isolated_db):
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)
        assert service.get_node(queued["id"], db=db).title.startswith("Reviewer left 1 comment on")

        _agent_comment(db, artifact_id, author_id="second", author="Editor")

        assert len(feedback_nodes(db, "owner")) == 2
        title = service.get_node(queued["id"], db=db).title
        assert title.startswith("Reviewer and Editor left 2 comments on")
    finally:
        db.close()


def test_a_suggestion_joins_the_pages_task(isolated_db):
    """Suggestions join too (was: its own task)."""
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)

        suggestion = _agent_comment(db, artifact_id, replacement="New")

        assert len(feedback_nodes(db, "owner")) == 2
        assert f"Comment {suggestion['id']}" in service.get_node(queued["id"], db=db).description
    finally:
        db.close()


def test_a_persons_comment_joins_an_agents_task_and_states_the_intent(isolated_db):
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)
        assert (queued["intent"], queued["intent_node_id"]) == (None, None)

        person, _ = add_person_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert joined.title.startswith("Reviewer and Steve left 2 comments on")
        # A task with no intent link has its intent restated from the person's comments.
        assert joined.intent.startswith("Answer the person's 1 comment on ")
        assert joined.intent_node_id is None
        assert f"Comment {person['id']}" in joined.description
        assert joined.description.startswith(queued["description"])
        assert USER_FRAMING in joined.description
        assert joined.description.count(AGENT_FRAMING) == 1
    finally:
        db.close()


def test_a_persons_comment_restates_the_intent_a_workers_task_inherited_from_its_parent(isolated_db):
    """Only a review request's task keeps a linked intent; a delegated worker's task is restated as before."""
    db = get_db()
    try:
        seed_thread(db, "lead", title="Lead")
        lead_plan = service.ensure_plan("thread", "lead", db=db)
        spawning = service.add_node(
            lead_plan.id, kind="task", title="Lead work", acceptance_criteria="The lead work is done.",
            intent="Finish the lead work", db=db,
        )
        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET spawned_thread_id='owner' WHERE id=?", (spawning.id,))
        artifact_id, _, queued = _queued_document(db)
        assert (queued["intent"], queued["intent_node_id"]) == (None, spawning.id)

        add_person_comment(db, artifact_id)

        joined = service.get_node(queued["id"], db=db)
        assert joined.intent.startswith("Answer the person's 1 comment on ")
    finally:
        db.close()


def test_an_agents_comment_joins_a_persons_task_without_dropping_its_intent(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, seed_document(db, "owner"))
        add_person_comment(db, artifact_id)
        _, queued = feedback_nodes(db, "owner")
        assert queued["intent"].startswith("Answer the person's 1 comment on ")

        agent = _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert joined.title.startswith("Steve and Reviewer left 2 comments on")
        assert joined.intent == queued["intent"]
        assert f"Comment {agent['id']}" in joined.description
        assert joined.description.startswith(queued["description"])
        assert AGENT_FRAMING in joined.description
        assert joined.description.count(USER_FRAMING) == 1
    finally:
        db.close()


def _agent_edit(db, artifact_id: str) -> None:
    with write_transaction(db, scope="test_document_join_edit") as connection:
        feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="agent", author_id="author",
            actor_display="Reviewer", path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.close_batch(db, batches(db, state="open")[0]["id"], "quiet")


def test_an_agents_comment_joining_its_own_edit_only_task_brings_the_framing(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _busy(db)
        _agent_edit(db, artifact_id)
        _, queued = feedback_nodes(db, "owner")
        assert AGENT_FRAMING not in queued["description"]

        _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert joined.description.count(AGENT_FRAMING) == 1
        assert COMMENT_ACCEPTANCE in joined.acceptance_criteria
    finally:
        db.close()


def test_a_persons_comment_joining_their_own_edit_only_task_brings_the_framing(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, seed_document(db, "owner"))
        with write_transaction(db, scope="test_document_join_edit") as connection:
            batch_id = feedback_batch_edits.record_edit(
                connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
                author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Steve",
                path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
            )
        feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
        _, queued = feedback_nodes(db, "owner")
        assert USER_FRAMING not in queued["description"]

        add_person_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert joined.description.count(USER_FRAMING) == 1
        assert COMMENT_ACCEPTANCE in joined.acceptance_criteria
        assert joined.title.startswith("Steve edited ") and joined.title.endswith(" and left 1 comment")
    finally:
        db.close()


def test_a_later_comment_from_an_earlier_author_keeps_the_names_in_first_seen_order(isolated_db):
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)

        _agent_comment(db, artifact_id, author_id="second", author="Editor")
        _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        assert service.get_node(queued["id"], db=db).title.startswith("Reviewer and Editor left 3 comments on")
    finally:
        db.close()


def test_comment_joins_a_task_set_aside_in_later_and_brings_it_back(isolated_db):
    """A parked task comes back when something joins it (was: its own task)."""
    db = get_db()
    try:
        artifact_id, _, queued = _queued_document(db)
        mutations.edit_node(queued["id"], later=True, reason="test", provenance="test", db=db)
        db.commit()

        comment = _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        joined = service.get_node(queued["id"], db=db)
        assert f"Comment {comment['id']}" in joined.description
        assert not joined.later
        flips = db.execute(
            "SELECT json_extract(payload_json,'$.later') AS later FROM plan_node_events "
            "WHERE node_id=? AND event='node_later' ORDER BY rowid", (queued["id"],),
        ).fetchall()
        assert [row["later"] for row in flips] == [1, 0]
    finally:
        db.close()


def test_a_comment_joining_an_edit_only_task_recounts_its_acceptance(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        seed_thread(db, "author", title="Reviewer")
        artifact_id = seed_document(db, "owner")
        _busy(db)
        _agent_edit(db, artifact_id)
        _, queued = feedback_nodes(db, "owner")
        assert COMMENT_ACCEPTANCE not in queued["acceptance_criteria"]

        _agent_comment(db, artifact_id)

        joined = service.get_node(queued["id"], db=db)
        assert COMMENT_ACCEPTANCE in joined.acceptance_criteria and EDIT_ACCEPTANCE in joined.acceptance_criteria
    finally:
        db.close()


def _settle(db, comment_id: str) -> None:
    comments.update(comment_id, {"resolved": True}, db=db)


def test_a_mixed_task_stays_with_its_owner_when_the_persons_comment_is_settled_last(isolated_db):
    db = get_db()
    try:
        artifact_id, agent, queued = _queued_document(db)
        person, _ = add_person_comment(db, artifact_id)
        assert len(feedback_nodes(db, "owner")) == 2
        _settle(db, agent["id"])

        _settle(db, person["id"])

        assert service.get_node(queued["id"], db=db).state != "accepted"
    finally:
        db.close()


def test_a_mixed_task_stays_with_its_owner_when_the_agents_comment_is_settled_last(isolated_db):
    db = get_db()
    try:
        artifact_id, agent, queued = _queued_document(db)
        person, _ = add_person_comment(db, artifact_id)
        _settle(db, person["id"])

        _settle(db, agent["id"])

        assert service.get_node(queued["id"], db=db).state != "accepted"
    finally:
        db.close()


def test_a_task_of_only_agent_comments_still_settles_when_all_are_resolved(isolated_db):
    db = get_db()
    try:
        artifact_id, second, queued = _queued_document(db)
        third = _agent_comment(db, artifact_id)

        _settle(db, second["id"])
        _settle(db, third["id"])

        assert service.get_node(queued["id"], db=db).state == "accepted"
    finally:
        db.close()


def test_a_task_holding_only_persons_comments_is_not_settled_by_resolving_them(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, seed_document(db, "owner"))
        first, _ = add_person_comment(db, artifact_id)
        second, _ = add_person_comment(db, artifact_id)
        _, queued = feedback_nodes(db, "owner")

        _settle(db, first["id"])
        _settle(db, second["id"])

        assert service.get_node(queued["id"], db=db).state != "accepted"
    finally:
        db.close()


def _person_edit(db, artifact_id: str) -> None:
    with write_transaction(db, scope="test_document_join_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Steve",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)


def _queued_edit_task(db, edit) -> tuple[str, dict]:
    """A document whose owner is busy with a first comment's task while an edit-only task waits."""
    seed_thread(db, "owner")
    seed_thread(db, "author", title="Reviewer")
    seed_thread(db, "second", title="Editor")
    artifact_id = seed_document(db, "owner")
    _busy(db)
    edit(db, artifact_id)
    _, queued = feedback_nodes(db, "owner")
    assert db.execute(_HANDED, (queued["id"],)).fetchone() is None
    return artifact_id, queued


def test_an_agents_comment_joining_a_persons_edit_only_task_keeps_the_persons_name(isolated_db):
    db = get_db()
    try:
        artifact_id, queued = _queued_edit_task(db, _person_edit)
        assert queued["title"].startswith("Steve edited ")

        _agent_comment(db, artifact_id)

        assert len(feedback_nodes(db, "owner")) == 2
        title = service.get_node(queued["id"], db=db).title
        assert title.startswith("Steve and Reviewer left feedback on ") and "The user" not in title
    finally:
        db.close()


def test_a_title_never_says_the_one_who_only_commented_edited(isolated_db):
    db = get_db()
    try:
        artifact_id, queued = _queued_edit_task(db, _agent_edit)
        assert queued["title"].startswith("Reviewer edited ")

        add_person_comment(db, artifact_id)
        assert service.get_node(queued["id"], db=db).title.startswith("Reviewer and Steve left feedback on ")

        _agent_comment(db, artifact_id, author_id="second", author="Editor")
        title = service.get_node(queued["id"], db=db).title
        assert title.startswith("3 authors left feedback on ")
        assert " edited " not in title
    finally:
        db.close()
