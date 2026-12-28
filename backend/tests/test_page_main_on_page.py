"""A page main took while free stays main's while its running turn is answering it, whatever that turn's selection.

A page wake joins the task without selecting it, so a turn answering one reads as on unrelated work. What lands
next goes to a side run only when main's running turn took no wake for the page task and main holds nothing given
by name; then main's untaken page wake is cancelled, so the agent sees each item in one run only.
"""

from __future__ import annotations

import pytest

from doc_feedback_helpers import add_comment, deliver_person_comment
from doceditor import feedback_answered, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import busy_elsewhere
from plan_execution_helpers import finish_turn, open_turn


@pytest.fixture
def db(isolated_db, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    connection = get_db()
    connection.started = started
    yield connection
    connection.close()


def _batch(db, comment_id: str):
    return db.execute(
        "SELECT b.* FROM doc_feedback_batches b JOIN doc_feedback_batch_items i ON i.batch_id=b.id "
        "WHERE i.comment_id=?", (comment_id,)).fetchone()


def _message(db, message_id: str):
    return db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()


def _new_comment(db, artifact_id: str, body: str, parent_id: str | None = None) -> dict:
    """The person's comment (a new thread unless ``parent_id``), delivered now as the due sweep does.

    Bodies are unique per test: the other document's task wake quotes the helpers' default body.
    """
    row, feedback = add_comment(
        db, artifact_id, author_kind="user", author_id=None, author="Sam", parent_id=parent_id, body=body)
    deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    return row


def _given_to_main(db, page: str) -> int:
    return db.execute(f"SELECT COUNT(*) FROM doc_feedback_batches b WHERE b.delivered_node_id=? "
                      f"AND {feedback_answered._GIVEN_TO_MAIN}", (page,)).fetchone()[0]


def _shown_to_main(db, text: str) -> list[str]:
    """Wakes main has yet to take whose text holds ``text``."""
    return [str(row[0]) for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='owner' AND delivery_state='queued' AND active_turn_id IS NULL "
        "AND content LIKE ?", (f"%{text}%",))]


def _main_took_the_page_while_free(db) -> tuple[str, str, dict, str]:
    """Idle agent with an unrelated selection; the person's reply lands, so main takes the page and is woken.
    Returns the artifact, the page task, the reply and its wake."""
    artifact_id, root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    db.execute("DELETE FROM doc_page_claims")
    db.commit()
    first = _new_comment(db, artifact_id, "First point.", parent_id=root["id"])
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    wake = _batch(db, first["id"])["given_message_id"]
    assert wake is not None and _message(db, wake)["delivery_state"] == "queued"
    return artifact_id, page, first, str(wake)


def _take(db, wake: str, turn_id: str = "turn-1") -> None:
    """The main run's turn takes the queued wake, as ``assign_turn`` records it."""
    db.execute("UPDATE messages SET active_turn_id=? WHERE id=?", (turn_id, wake))
    db.commit()


def test_a_comment_landing_while_main_s_turn_answers_the_page_goes_to_main_and_no_side_run_starts(db):
    """Main's turn claimed the page wake first: its selection is unchanged (unrelated), yet it is on the page."""
    artifact_id, page, _first, wake = _main_took_the_page_while_free(db)
    open_turn(db, "owner")
    _take(db, wake)
    assert page_claims.main_state(db, "owner", page) == page_claims.UNRELATED

    second = _new_comment(db, artifact_id, "Second point.")

    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN and db.started == []
    batch = _batch(db, second["id"])
    assert batch["given_run"] is None and batch["given_message_id"] not in (None, wake)
    assert _message(db, batch["given_message_id"])["delivery_state"] == "queued"
    assert _message(db, wake)["delivery_state"] == "queued" and _message(db, wake)["active_turn_id"] == "turn-1"


def test_a_comment_landing_before_main_takes_the_page_wake_goes_to_a_side_run_and_the_wake_carries_nothing(db):
    """The wake is untaken and main's running turn is on unrelated work: a side run takes both batches, main's
    wake is cancelled with its row kept, neither batch is given or shown to main, and when the run ends with one
    item open a re-wake carries only that item."""
    artifact_id, page, first, wake = _main_took_the_page_while_free(db)
    open_turn(db, "owner")

    second = _new_comment(db, artifact_id, "Second point.")

    claim = page_claims.holder(db, page)
    assert claim["holder"] == page_claims.FORK and db.started == [claim["fork_id"]]
    assert _message(db, wake)["delivery_state"] == "cancelled" and _message(db, wake)["active_turn_id"] is None
    for comment in (first, second):
        assert tuple(_batch(db, comment["id"])[key] for key in ("given_run", "given_message_id")) == (
            claim["fork_id"], None)
    assert _given_to_main(db, page) == 0
    assert _shown_to_main(db, "Second point.") == [] and _shown_to_main(db, "First point.") == []

    # The run answers the second comment and ends with the first still open while main is free.
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id=?", (_batch(db, second["id"])["id"],))
    finish_turn(db, "turn-1")
    with write_transaction(db, scope="test_main_on_page_release") as connection:
        assert page_claims.release_side_run(connection, claim["fork_id"], note=None, writes=0) == page_claims.MAIN

    rewake = _batch(db, first["id"])["given_message_id"]
    assert rewake not in (None, wake) and _message(db, rewake)["delivery_state"] == "queued"
    assert _batch(db, second["id"])["given_message_id"] is None
    assert "Second point." not in str(_message(db, rewake)["content"])
    assert _message(db, wake)["delivery_state"] == "cancelled"


def test_a_comment_landing_after_main_s_page_turn_ended_goes_to_a_side_run(db):
    """A turn took the page wake and ended; a new turn runs on unrelated work: the earlier page turn is over."""
    artifact_id, page, _first, wake = _main_took_the_page_while_free(db)
    open_turn(db, "owner")
    _take(db, wake)
    finish_turn(db, "turn-1")
    open_turn(db, "owner", "turn-2")

    _new_comment(db, artifact_id, "Second point.")

    claim = page_claims.holder(db, page)
    assert claim["holder"] == page_claims.FORK and db.started == [claim["fork_id"]]


def test_a_page_main_was_given_by_name_stays_main_s_until_its_next_break(db):
    """Batches given to main by name record no turn: main keeps the page while it holds any still owed."""
    artifact_id, page, first, wake = _main_took_the_page_while_free(db)
    with write_transaction(db, scope="test_main_on_page_by_name") as connection:
        feedback_answered.give(connection, [str(_batch(connection, first["id"])["id"])], run=feedback_answered.MAIN)
    open_turn(db, "owner")

    _new_comment(db, artifact_id, "Second point.")

    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN and db.started == []
