"""A main turn's end checks the edits main was given, only while it holds the page.

Each test ends turns through the turn end's one write (``automation.turn_end_effects``), as every
harness does.
"""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path

import pytest

from doc_feedback_helpers import add_person_comment, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comments, feedback_answered, feedback_batch_edits, feedback_batches, page_breaks, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import busy_elsewhere
from plan_execution_helpers import open_turn
from plans import service
from plans.boundary import PlanActor, mutate

OWNER = PlanActor("owner", "owner-token", None)
MAIN_T1 = dataclasses.replace(OWNER, turn_id="turn-1")


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


def _turn_end(outcome: str) -> None:
    from automation.plan_liveness_terminal import on_thread_turn_complete
    from automation.turn_end_effects import _record_turn_end

    _record_turn_end(on_thread_turn_complete, "owner", {"outcome": outcome})


def _edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_main_turn_end_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def _wake_with(db, batch_ids: list[str], *, taken_by: str | None) -> str:
    """A live delivery to main carrying the batches; ``taken_by`` a turn that took it, or still queued."""
    from infra.input_admission import accept_thread_input

    message_id = f"plan-wake:test:{uuid.uuid4().hex[:8]}"
    accept_thread_input("owner", role="user", content="Sam edited the page.", intent="apply_now",
                        message_id=message_id, db=db)
    if taken_by is not None:
        db.execute("UPDATE messages SET active_turn_id=? WHERE id=?", (taken_by, message_id))
    db.commit()
    feedback_answered.give(db, batch_ids, message_id=message_id)
    db.commit()
    return message_id


def _start(db, node_id: str) -> None:
    node = service._node_row(db, node_id)
    mutate(str(node["plan_id"]), "start", {"node_id": node_id, "expected_revision": node["revision"]},
           actor=OWNER, provenance="test.main_turn_end", mutation_id=uuid.uuid4().hex, db=db)


def _finish(db, node_id: str) -> None:
    node = service._node_row(db, node_id)
    mutate(str(node["plan_id"]), "mark_done",
           {"node_id": node_id, "expected_revision": node["revision"], "evidence": "Answered on the page.",
            "verification_result": "passed"},
           actor=MAIN_T1, provenance="test.main_turn_end", mutation_id=uuid.uuid4().hex, db=db)


def _checked(db, batch_id: str):
    return db.execute("SELECT edit_checked_at FROM doc_feedback_batches WHERE id=?", (batch_id,)).fetchone()[0]


def _on_its_page(db) -> tuple[str, str]:
    """Main holds the page and works its page task; the person's comment is answered. (artifact, page)."""
    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    comment, _ = add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    with write_transaction(db, scope="test_main_turn_end_reply") as connection:
        comments.create(artifact_id, body="Done.", author="Owner", author_kind="agent", author_thread_id="owner",
                        parent_id=comment["id"], client_id=str(uuid.uuid4())[:12], db=connection)
    _start(db, page)
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    return artifact_id, page


def test_a_failed_turn_checks_nothing_and_the_next_clean_turn_on_the_page_checks_it(isolated_db):
    """T0 is given an edit and fails; T1 stays on the page task; finish allowed after T1's end."""
    db = get_db()
    try:
        artifact_id, page = _on_its_page(db)
        edit = _edit(db, artifact_id)
        _wake_with(db, [edit], taken_by="turn-0")
        _turn_end("error")
        assert _checked(db, edit) is None

        # T1: the edit was given to main, so the finish check lets main finish; its clean end checks the edit.
        _finish(db, page)
        assert service._node_row(db, page)["state"] == "accepted"
        page_breaks.on_break("owner", page, page_breaks.RELEASE)
        assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
        _turn_end("completed")
        assert _checked(db, edit) is not None
        assert page_claims.holder(db, page) is None
    finally:
        db.close()


def test_a_turn_that_finishes_the_page_and_then_fails_checks_nothing_and_lets_the_page_go(isolated_db):
    db = get_db()
    try:
        artifact_id, page = _on_its_page(db)
        edit = _edit(db, artifact_id)
        _wake_with(db, [edit], taken_by="turn-1")
        _finish(db, page)
        page_breaks.on_break("owner", page, page_breaks.RELEASE)
        _turn_end("error")
        assert _checked(db, edit) is None
        assert page_claims.holder(db, page) is None
    finally:
        db.close()


def test_a_running_turn_s_page_task_still_owes_an_edit_main_was_not_given(isolated_db):
    """T0 failed and was never given the edit (its wake is still queued): the finish check refuses it."""
    db = get_db()
    try:
        artifact_id, page = _on_its_page(db)
        edit = _edit(db, artifact_id)
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        _turn_end("error")
        with pytest.raises(service.PlanError):
            _finish(db, page)
    finally:
        db.close()


def test_after_a_failed_turn_main_moving_to_unrelated_work_hands_the_edit_to_a_side_run_unchecked(
        isolated_db, started):
    """T0 fails, then main moves to unrelated work: the edit goes to a side run, not checked."""
    db = get_db()
    try:
        artifact_id, _root, nodes = busy_elsewhere(db)
        page, busy = nodes["page"]["id"], nodes["busy"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,claimed_at) VALUES (?,?,'main','t')",
                   (page, "owner"))
        db.commit()
        edit = _edit(db, artifact_id)
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        _wake_with(db, [edit], taken_by="turn-0")
        _turn_end("error")

        open_turn(db, "owner")
        page_breaks.on_break("owner", busy, page_breaks.START)
        claim = page_claims.holder(db, page)
        assert claim["holder"] == page_claims.FORK
        row = db.execute("SELECT given_run, edit_checked_at FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()
        assert (row["given_run"], row["edit_checked_at"]) == (claim["fork_id"], None)

        # The unrelated turn's clean end checks nothing (no made-up checks).
        _turn_end("completed")
        assert _checked(db, edit) is None
    finally:
        db.close()


def test_a_wake_queued_but_never_taken_is_not_given_and_the_finish_is_still_refused(isolated_db):
    db = get_db()
    try:
        artifact_id, page = _on_its_page(db)
        edit = _edit(db, artifact_id)
        _wake_with(db, [edit], taken_by=None)
        _turn_end("completed")
        assert _checked(db, edit) is None
        with pytest.raises(service.PlanError):
            _finish(db, page)
    finally:
        db.close()


def test_main_holding_a_page_while_on_unrelated_work_checks_nothing_at_its_end(isolated_db):
    """Before its break lets the page go, an unrelated turn's clean end still checks no edit of it."""
    db = get_db()
    try:
        artifact_id, _root, nodes = busy_elsewhere(db)
        page = nodes["page"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,claimed_at) VALUES (?,?,'main','t')",
                   (page, "owner"))
        db.commit()
        edit = _edit(db, artifact_id)
        db.execute("UPDATE doc_feedback_batches SET given_run='main', given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        _turn_end("completed")
        assert _checked(db, edit) is None
    finally:
        db.close()


def test_a_thread_holding_no_page_reads_once_at_its_turn_end(isolated_db, monkeypatch):
    from plans import public

    db = get_db()
    try:
        seed_thread(db, "owner")
        db.commit()
    finally:
        db.close()

    def unread(*_args, **_kwargs):
        raise AssertionError("a thread holding no page read its selection")

    monkeypatch.setattr(public, "attributed_selection", unread)
    monkeypatch.setattr(public, "collect_wake_recipients", unread)
    db = get_db()
    try:
        with write_transaction(db, scope="test_main_turn_end_nothing") as connection:
            before = connection.total_changes
            assert page_breaks.main_turn_end(connection, "owner", clean=True, drives=[]) == 0
            assert connection.total_changes == before
            assert connection.execute("SELECT count(*) FROM messages WHERE thread_id='owner'").fetchone()[0] == 0
    finally:
        db.close()


def test_an_edit_in_the_delivery_that_selects_the_task_is_given_to_main_at_its_start(isolated_db):
    """A free agent's first delivery is an edit: it opens and selects the page task, and main takes the
    page with no wake. The start gives main the edit by name, so a clean turn end checks it and the
    finish is allowed."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        edit = _edit(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        page = str(node["id"])
        assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] == "main"

        _turn_end("completed")
        assert _checked(db, edit) is not None
        _finish(db, page)
        assert service._node_row(db, page)["state"] == "accepted"
    finally:
        db.close()
