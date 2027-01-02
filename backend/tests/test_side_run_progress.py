"""The note main hears while it is on related work and a side run has the page."""

from __future__ import annotations

import asyncio
import logging

import pytest

from doc_feedback_helpers import add_person_comment, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import page_claims, side_run_progress
from infra.database import get_db, write_transaction
from page_claim_helpers import side_run_page
from plan_execution_helpers import open_turn
from prompts import comment_side_run as text

FORK = "fork-1"
WAKES = "SELECT id, content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:side_run_progress:%' ORDER BY rowid"


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


def _related(db) -> tuple[str, str, str]:
    """A side run has the page while main works the page task itself; returns (doc, page, artifact)."""
    from plans import public

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    db.execute("UPDATE doc_page_claims SET holder='fork', fork_id=? WHERE node_id=?", (FORK, page))
    db.commit()
    open_turn(db, "owner")
    assert page_claims.main_state(db, "owner", page) == page_claims.RELATED
    return public.artifact_name(db, artifact_id), page, artifact_id


def _step(db, line: str, fork_id: str = FORK) -> str | None:
    with write_transaction(db, scope="test_side_run_step") as connection:
        return side_run_progress.on_step(connection, fork_id, line)


def _wakes(db) -> list:
    return db.execute(WAKES).fetchall()


def _take(db, message_id: str) -> None:
    """A turn claims the wake: the row stays queued until its batch settles (infra.thread_inputs)."""
    db.execute("UPDATE messages SET active_turn_id='turn-x' WHERE id=?", (message_id,))
    db.commit()


# --- the strings, whole --------------------------------------------------------------------------


def test_the_first_note_reads_whole():
    note = text.progress_note(None, "- replied to comment c1", doc="Design", first=True)
    note = text.progress_note(note, "- changed the page", doc="Design", first=True)
    assert note == (
        "Your side run on Design (you, copied from where you were, to work that page) has the page until it ends. "
        "Don't change the page or its comments until then. So far it has:\n- replied to comment c1\n- changed the page")


def test_a_later_note_opens_with_what_is_new_since_the_last_one():
    assert text.progress_note(None, "- resolved comment c2", doc="Design", first=False) == (
        "Your side run on Design still has the page. Don't change the page or its comments until it ends. "
        "Since the last note it has:\n- resolved comment c2")


def test_every_step_line_reads_whole():
    lines = [
        side_run_progress.step_line("edit_file", {"path": "x"}),
        side_run_progress.step_line("multi_edit", {"path": "x"}),
        side_run_progress.step_line("doc_comment_create", {"parent_id": "c1", "body": "Done."}),
        side_run_progress.step_line("doc_comment_create", {"body": "Note.", "quote": "a"}),
        side_run_progress.step_line("doc_comment_update", {"comment_id": "c2", "resolved": True}),
        side_run_progress.step_line("doc_comment_update", {"comment_id": "c3", "acked": True}),
        side_run_progress.step_line("doc_comment_update", {"comment_id": "s1", "decision": "accept"}),
        side_run_progress.step_line("doc_comment_update", {"comment_id": "s2", "decision": "reject"}),
    ]
    assert lines == [
        "- changed the page", "- changed the page", "- replied to comment c1", "- commented on the page",
        "- resolved comment c2", "- acknowledged comment c3", "- accepted suggestion s1",
        "- rejected suggestion s2",
    ]


def test_steps_outside_the_set_add_no_line():
    assert side_run_progress.step_line("doc_comment_update", {"comment_id": "c", "body": "edited"}) is None
    assert side_run_progress.step_line("doc_comment_update", {"comment_id": "c", "resolved": False}) is None
    assert side_run_progress.step_line("read_file", {"path": "x"}) is None


def test_the_closing_lines_read_whole():
    assert text.progress_end(finished=True, open_lines="- x") == "- finished. The page is yours now."
    assert text.progress_end(finished=False, open_lines="- an edit on Design, not checked yet") == (
        "- stopped before it finished. What it wrote stays, and the page is yours now.\n"
        "- an edit on Design, not checked yet")
    assert text.progress_end(finished=False, open_lines="") == (
        "- stopped before it finished. What it wrote stays, and the page is yours now.")


def test_page_changes_count_where_the_line_first_appeared_and_other_lines_keep_their_order():
    """A page change between two other step lines."""
    note = None
    for line in ["- replied to comment c1", "- changed the page", "- resolved comment c2",
                 "- changed the page", "- changed the page", "- accepted suggestion s1"]:
        note = text.progress_note(note, line, doc="D", first=True)
    assert note.split("\n")[1:] == [
        "- replied to comment c1", "- changed the page (3 times)", "- resolved comment c2",
        "- accepted suggestion s1"]


# --- one unread note per run ---------------------------------------------------------------------


def test_steps_merge_into_the_one_unread_note_and_the_count_rises(isolated_db):
    db = get_db()
    try:
        doc, _page, _artifact = _related(db)
        first = _step(db, "- changed the page")
        assert _step(db, "- replied to comment c1") == first
        assert _step(db, "- changed the page") == first
        (wake,) = _wakes(db)
        assert wake["content"] == (
            f"Your side run on {doc} (you, copied from where you were, to work that page) has the page until it ends. "
            "Don't change the page or its comments until then. So far it has:\n- changed the page (2 times)\n- replied to comment c1")
        meta = db.execute("SELECT metadata, delivery_intent FROM messages WHERE id=?", (first,)).fetchone()
        assert '"plan.side_run_progress"' in meta["metadata"] and meta["delivery_intent"] == "apply_now"
    finally:
        db.close()


@pytest.mark.parametrize("taken", ["claimed", "delivered"])
def test_a_note_a_turn_already_took_is_never_changed_and_a_new_one_carries_the_rest(isolated_db, taken):
    """The run never sees neither: the old note keeps what it said, the new one has only what is new."""
    db = get_db()
    try:
        doc, _page, _artifact = _related(db)
        first = _step(db, "- changed the page")
        if taken == "claimed":
            _take(db, first)
        else:
            db.execute("UPDATE messages SET delivery_state='delivered' WHERE id=?", (first,))
            db.commit()
        second = _step(db, "- changed the page")
        assert second != first and second.endswith(":2")
        old, new = _wakes(db)
        assert old["content"].endswith("So far it has:\n- changed the page")
        assert new["content"] == (
            f"Your side run on {doc} still has the page. Don't change the page or its comments until it ends. "
            "Since the last note it has:\n- changed the page")
    finally:
        db.close()


def test_main_on_unrelated_work_hears_no_step(isolated_db, started):
    db = get_db()
    try:
        _artifact, _root, _page, fork_id = side_run_page(db)
        assert _step(db, "- changed the page", fork_id) is None
        assert _wakes(db) == []
    finally:
        db.close()


def test_a_run_without_its_page_tells_nothing(isolated_db):
    db = get_db()
    try:
        _related(db)
        assert _step(db, "- changed the page", "another-fork") is None
        assert _wakes(db) == []
    finally:
        db.close()


# --- the end -------------------------------------------------------------------------------------


def test_a_clean_end_closes_the_note_and_leaves_no_news_row(isolated_db, started):
    db = get_db()
    try:
        _related(db)
        _step(db, "- changed the page")
        with write_transaction(db, scope="test_release") as connection:
            page_claims.release_side_run(connection, FORK, note=None, writes=1)
        (wake,) = _wakes(db)
        assert wake["content"].endswith("So far it has:\n- changed the page\n- finished. The page is yours now.")
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 0
    finally:
        db.close()


def test_a_failure_closes_the_note_with_what_is_still_open(isolated_db, started):
    db = get_db()
    try:
        _related(db)
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, FORK, at_limit=False)
        (wake,) = _wakes(db)
        lines = wake["content"].split("\n")
        assert lines[1] == "- stopped before it finished. What it wrote stays, and the page is yours now."
        assert lines[2].startswith("- ") and len(lines) == 3
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 0
    finally:
        db.close()


def test_a_failure_while_main_works_the_page_task_gives_main_the_page_and_its_edit(isolated_db, started):
    """"The page is yours now" holds: main has the page with the edit by name, so its finish isn't refused for it."""
    from pathlib import Path

    from doceditor import feedback_answered, feedback_batch_edits, feedback_batches

    db = get_db()
    try:
        _doc, page, artifact_id = _related(db)
        with write_transaction(db, scope="test_side_run_edit") as connection:
            edit = feedback_batch_edits.record_edit(
                connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
                author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
                path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
            )
        deliver_person_comment(db, [edit], artifact_id)
        with write_transaction(db, scope="test_give") as connection:
            feedback_answered.give(connection, [edit], run=FORK)
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, FORK, at_limit=False)
        claim = page_claims.holder(db, page)
        assert (claim["holder"], claim["fork_id"]) == ("main", None)
        assert db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] == "main"
        assert feedback_answered.owed_at_finish(db, page, feedback_answered.MAIN)[1] == []
        assert started == []
    finally:
        db.close()


def test_a_stop_at_a_limit_adds_no_closing_line_its_break_tells_it(isolated_db, started):
    db = get_db()
    try:
        _related(db)
        _step(db, "- changed the page")
        with write_transaction(db, scope="test_fail") as connection:
            assert page_claims.fail_side_run(connection, FORK, at_limit=True)
        (wake,) = _wakes(db)
        assert wake["content"].endswith("So far it has:\n- changed the page")
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 0
    finally:
        db.close()


def test_an_end_main_cannot_be_told_of_leaves_the_news_row(isolated_db, started, monkeypatch):
    """Worst case a duplicate, never a loss."""
    from plans import public

    db = get_db()
    try:
        _related(db)
        monkeypatch.setattr(public, "append_side_run_progress", lambda *_args, **_kwargs: None)
        with write_transaction(db, scope="test_release") as connection:
            page_claims.release_side_run(connection, FORK, note=None, writes=1)
        assert db.execute("SELECT COUNT(*) FROM doc_page_news WHERE kind='side_run'").fetchone()[0] == 1
    finally:
        db.close()


# --- the executor's step ---------------------------------------------------------------------------


def test_a_step_is_told_through_the_runtime_and_a_failure_to_tell_never_reaches_the_run(
        isolated_db, monkeypatch, caplog):
    from core import comment_side_run_runtime as runtime

    db = get_db()
    try:
        _related(db)
    finally:
        db.close()
    asyncio.run(runtime.record_step(FORK, "edit_file", {"path": "x"}))
    db = get_db()
    try:
        (wake,) = _wakes(db)
        assert wake["content"].endswith("- changed the page")
    finally:
        db.close()

    def broken(*_args, **_kwargs):
        raise RuntimeError("queue write failed")

    monkeypatch.setattr(side_run_progress, "on_step", broken)
    with caplog.at_level(logging.ERROR):
        asyncio.run(runtime.record_step(FORK, "edit_file", {"path": "x"}))
    assert "side run progress note failed" in caplog.text
