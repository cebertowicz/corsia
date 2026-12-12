"""A feedback batch whose document was retired is delivered on the live document, or settles once (#2617).

Closing a batch links its task to the document, which needs an active identity. A batch left on a retired one
used to raise at every sweep and stay open for good, so its agent never heard about a person's comment.
"""

from __future__ import annotations

import logging

import pytest

from doc_feedback_helpers import add_comment, batches, seed_document, seed_thread
from doceditor import feedback_batches, feedback_delivery
from infra.database import get_db, write_transaction
from plans import public
from registry import models
from test_doc_review_requests import review_env, stored  # noqa: F401 - review_env is a fixture
from test_doc_review_node_compatibility import request as escalated_request

FAR_FUTURE = "9999-12-31T00:00:00+00:00"
UNREACHABLE_TEXT = "was not delivered: the document was deleted or can no longer be reached."


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    seed_thread(connection, "owner")
    seed_thread(connection, "author")
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def notes(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(feedback_delivery, "append_thread_context_note", lambda db, **kw: sent.append(kw))
    return sent


def _retire(db, source: str, successor: str | None, cause: str) -> None:
    db.execute("UPDATE artifact_identities SET state='tombstone' WHERE id=?", (source,))
    db.execute(
        "UPDATE artifact_identities SET metadata=json_set(COALESCE(NULLIF(metadata,''),'{}'),'$.retired_cause',?) WHERE id=?",
        (cause, source),
    )
    if successor:
        db.execute("UPDATE artifact_identities SET metadata=json_set(metadata,'$.successor_id',?) WHERE id=?",
                   (successor, source))
    db.commit()


def _reviewer_turn_end(db) -> None:
    with write_transaction(db, scope="test_reviewer_turn_end") as connection:
        feedback_batches.close_for_turn_end(connection, "reviewer")


def test_a_batch_on_a_retired_identity_is_delivered_on_the_live_document(db):
    source, live = seed_document(db, "owner"), seed_document(db, "owner")
    add_comment(db, source, author_kind="user", author="Steve")
    _retire(db, source, live, "promoted")
    feedback_batches.close_due(FAR_FUTURE, db=db)
    (batch,) = batches(db)
    assert (batch["artifact_id"], batch["state"], batch["delivery_outcome"]) == (live, "delivered", "node")


def test_a_batch_on_a_document_with_no_live_identity_settles_once_and_its_agent_is_told_once(db, notes, caplog):
    source = seed_document(db, "owner")
    comment, _ = add_comment(db, source, author_kind="agent", author_id="author", author="Author")
    _retire(db, source, None, "file_gone")
    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            feedback_batches.close_due(FAR_FUTURE, db=db)
    (batch,) = batches(db)
    assert (batch["state"], batch["undelivered_reason"]) == ("undelivered", feedback_delivery.UNREACHABLE)
    assert not [record for record in caplog.records if "failed to close" in record.getMessage()]
    assert len(notes) == 1 and notes[0]["thread_id"] == "author"
    assert notes[0]["summary"].endswith(UNREACHABLE_TEXT) and comment["id"] in notes[0]["summary"]
    assert "Retry" not in notes[0]["summary"]


def test_a_chain_that_ends_in_a_deleted_document_settles_the_same_way(db, notes):
    source, middle = seed_document(db, "owner"), seed_document(db, "owner")
    add_comment(db, source, author_kind="agent", author_id="author", author="Author")
    _retire(db, source, middle, "promoted")
    models.retire(middle, tombstone=True, cause="file_gone", db=db)
    feedback_batches.close_due(FAR_FUTURE, db=db)
    assert [b["state"] for b in batches(db)] == ["undelivered"] and len(notes) == 1


def test_a_re_keyed_batch_answers_the_review_request_that_sits_on_the_live_identity(review_env):
    db, source = review_env
    live = seed_document(db, "owner", name="Promoted.md")
    result = escalated_request(db, source)
    add_comment(db, source, author_id="reviewer")
    # The state the move leaves: the promote carried the request and the comment to the live identity, but the
    # batch (which collided there) stayed on the retired one.
    _retire(db, source, live, "promoted")
    db.execute("UPDATE doc_review_requests SET artifact_id=? WHERE id=?", (live, result["id"]))
    db.execute("UPDATE doc_comments SET artifact_id=? WHERE artifact_id=?", (live, source))
    db.commit()
    feedback_batches.close_due(FAR_FUTURE, db=db)
    (batch,) = batches(db)
    assert (batch["artifact_id"], batch["state"]) == (live, "delivered")
    # The comment reached the owner at once; the reviewer's turn end finishes the review (O24).
    assert stored(db, result["id"])["state"] == "handed_back"
    _reviewer_turn_end(db)
    assert stored(db, result["id"])["state"] == "submitted"
    assert public.get_node(result["node_id"], db=db).state == "accepted"


@pytest.mark.parametrize('state', ['open', 'undelivered'])
def test_migrated_project_recipient_rekeys_before_settling_live_person_review(review_env, state):
    db, source = review_env
    live = seed_document(db, "owner", name="Promoted.md")
    result = escalated_request(db, source)
    add_comment(db, source, author_id="reviewer")
    _retire(db, source, live, "promoted")
    db.execute("UPDATE artifact_registrations SET parent_thread_id='ui' WHERE artifact_id=?", (live,))
    db.execute("UPDATE doc_review_requests SET artifact_id=? WHERE id=?", (live, result["id"]))
    db.execute("UPDATE doc_comments SET artifact_id=? WHERE artifact_id=?", (live, source))
    db.execute("UPDATE doc_feedback_batches SET recipient_id='project:legacy',state=?,attempts=2,undelivered_reason='owner_unavailable'", (state,))
    from infra.migration_202_to_203_feedback_recipients import migrate_202_to_203, reverse_203_to_202
    migrate_202_to_203(db)
    db.commit()
    if state == 'open':
        feedback_batches.close_due(FAR_FUTURE, db=db)
    else:
        assert feedback_batches.retry_batch(db, batches(db)[0]['id'])[0]
    reverse_203_to_202(db)
    (batch,) = batches(db)
    assert batch['attempts'] == 3 and batch['undelivered_reason'] is None
    assert not feedback_batches.retry_batch(db, batch['id'])[0]
    assert (batch["artifact_id"], batch["recipient_id"], batch["delivery_outcome"]) == (live, "ui", "ui")
    if state == 'open':
        # A delivery that closed at once does not finish the review; the reviewer's turn end does (O24).
        assert stored(db, result["id"])["state"] == "handed_back"
        _reviewer_turn_end(db)
    # A retry that delivers with no reviewer turn running finishes it through the same turn-end step.
    assert stored(db, result["id"])["state"] == "submitted"
    assert public.get_node(result["node_id"], db=db).state == "accepted"


def test_legacy_project_recipient_without_live_identity_keeps_ui_outcome(db, notes):
    source = seed_document(db, "owner")
    add_comment(db, source, author_kind="agent", author_id="author", author="Author")
    db.execute("UPDATE doc_feedback_batches SET recipient_id='project:legacy'")
    _retire(db, source, None, "file_gone")
    from infra.migration_202_to_203_feedback_recipients import migrate_202_to_203
    migrate_202_to_203(db)
    db.commit()
    feedback_batches.close_due(FAR_FUTURE, db=db)
    (batch,) = batches(db)
    assert (batch["artifact_id"], batch["recipient_id"], batch["state"], batch["delivery_outcome"]) == (
        source, "ui", "delivered", "ui"
    )
    assert notes == []


def test_a_persons_batch_on_a_document_with_no_live_identity_settles_silently(db, notes):
    source = seed_document(db, "owner")
    add_comment(db, source, author_kind="user", author="Steve")
    _retire(db, source, None, "file_gone")
    feedback_batches.close_due(FAR_FUTURE, db=db)
    assert [b["state"] for b in batches(db)] == ["undelivered"] and notes == []
