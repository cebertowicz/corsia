"""The agent's break, as its page tasks see it.

A break is a plans attempt transition for the agent's thread; ``doceditor.page_breaks.on_break``
runs once it has committed. Each test sets the page up, commits, and breaks.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from pathlib import Path

import pytest

from doc_feedback_helpers import add_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comments, feedback_batch_edits, feedback_batches, page_breaks, page_claims, page_news
from infra.database import get_db, write_transaction
from page_claim_helpers import busy_elsewhere
from plan_execution_helpers import open_turn
from plans import admission, public, service
from plans.boundary import PlanActor, mutate
from prompts.plan_wakes import WAKE_CHIPS

OWNER = PlanActor("owner", "owner-token", None)
MAIN_T1 = dataclasses.replace(OWNER, turn_id="turn-1")
TASK = "Sam left 1 comment on Design"
NOTE_WAKES = "SELECT id, content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:page_news:%' ORDER BY rowid"


def add_person_comment(db, artifact_id: str) -> tuple[dict, dict]:
    """A comment from the person (Sam), delivered now as the due sweep does at its deadline."""
    row, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Sam")
    if feedback["batch_ids"]:
        feedback_batches.deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    return row, feedback


@pytest.fixture
def started(monkeypatch):
    """Side runs a break started, by fork id; none really starts."""
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


def _page(db) -> tuple[str, dict, str]:
    """The owner's page task holding one comment from the person; returns (document, comment, task)."""
    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner", name="Design.md")
    comment, _ = add_person_comment(db, artifact_id)
    node = feedback_nodes(db, "owner")[-1]
    return artifact_id, comment, str(node["id"])


def _busy(db) -> tuple[dict, str, str]:
    """The owner works another document's task; Design's page task waits. Returns (Design's comment, page, busy)."""
    seed_thread(db, "owner")
    add_person_comment(db, seed_document(db, "owner", name="Other.md"))
    comment, _ = add_person_comment(db, seed_document(db, "owner", name="Design.md"))
    busy, page = feedback_nodes(db, "owner")
    return comment, str(page["id"]), str(busy["id"])


def _reply(db, artifact_id: str, parent_id: str) -> None:
    with write_transaction(db, scope="test_page_break_reply") as connection:
        comments.create(artifact_id, body="Done, see the change.", author="Owner", author_kind="agent",
                        author_thread_id="owner", parent_id=parent_id, client_id=str(uuid.uuid4())[:12],
                        db=connection)


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_page_break_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    feedback_batches.deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def _claim(db, node_id: str, holder: str | None, fork_id: str | None = None, *,
           blocked_by: str = "usage_limit") -> None:
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))
    if holder is not None:
        db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at,blocked_by) "
                   "VALUES (?,?,?,?,'t',?)", (node_id, "owner", holder, fork_id,
                                              blocked_by if holder == "blocked" else None))
    db.commit()


def _holder(db, node_id: str):
    row = page_claims.holder(db, node_id)
    return None if row is None else (row["holder"], row["fork_id"])


def _given(db, node_id: str) -> set:
    return {row[0] for row in db.execute(
        "SELECT given_run FROM doc_feedback_batches WHERE delivered_node_id=?", (node_id,))}


def _news(db, node_id: str, text: str, kind: str = "side_run") -> None:
    with write_transaction(db, scope="test_page_break_news") as connection:
        page_news.add(connection, thread_id="owner", node_id=node_id, kind=kind, text=text)


def _news_count(db) -> int:
    return db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0]


def _notes(db) -> list:
    return db.execute(NOTE_WAKES).fetchall()


def _finish(db, node_id: str, *, actor: PlanActor = MAIN_T1) -> dict:
    node = service._node_row(db, node_id)
    return mutate(str(node["plan_id"]), "mark_done",
                  {"node_id": node_id, "expected_revision": node["revision"], "evidence": "Answered on the page.",
                   "verification_result": "passed"},
                  actor=actor, provenance="test.page_breaks", mutation_id=uuid.uuid4().hex, db=db).result


def _selected(db, node_id: str) -> None:
    """The main run's selection is this task (related work for its own page)."""
    current = admission_attempt(db)
    if current is not None and current != node_id:
        with write_transaction(db, scope="test_page_break_release"):
            admission.release(current, "test", db=db)
    if admission_attempt(db) != node_id:
        node = service._node_row(db, node_id)
        mutate(str(node["plan_id"]), "start", {"node_id": node_id, "expected_revision": node["revision"]},
               actor=OWNER, provenance="test.page_breaks", mutation_id=uuid.uuid4().hex, db=db)


def admission_attempt(db) -> str | None:
    row = db.execute("SELECT node_id FROM plan_node_attempts WHERE executor_thread_id='owner' AND released_at IS NULL").fetchone()
    return None if row is None else str(row[0])


# --- One read when there is nothing to do --------------------------------------------------------


def test_a_break_with_no_claim_no_news_and_no_page_task_reads_once_and_writes_nothing(isolated_db, monkeypatch):
    db = get_db()
    try:
        seed_thread(db, "owner")
        db.commit()
    finally:
        db.close()
    reads: list[str] = []
    # on_break imports these at call time, so the patched module attributes are the ones it uses.
    import infra.database as database

    class Counting:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, params=()):
            reads.append(sql)
            return self.inner.execute(sql, params)

        def close(self):
            self.inner.close()

    def writes(*_args, **_kwargs):
        raise AssertionError("a break with nothing to do opened a write")

    monkeypatch.setattr(database, "get_db", lambda: Counting(get_db()))
    monkeypatch.setattr(database, "write_transaction", writes)

    page_breaks.on_break("owner", "no-such-task", page_breaks.START)
    page_breaks.on_break("owner", "no-such-task", page_breaks.RELEASE)

    assert len(reads) == 2


# --- main lets go of a page when it moves to unrelated work --------------------------------------


def test_main_moving_to_unrelated_work_lets_go_and_a_side_run_takes_what_is_owed(isolated_db, started):
    db = get_db()
    try:
        artifact_id, root, nodes = busy_elsewhere(db)
        page, busy = nodes["page"]["id"], nodes["busy"]["id"]
        _claim(db, page, "main")
        open_turn(db, "owner")
        assert admission_attempt(db) == busy

        page_breaks.on_break("owner", busy, page_breaks.START)

        holder, fork_id = _holder(db, page)
        assert holder == "fork" and started == [fork_id]
        assert _given(db, page) == {fork_id}
        # The busy page is main's selection: related, so it keeps it.
        assert _holder(db, busy) == ("main", None)
    finally:
        db.close()


def test_main_on_its_page_task_keeps_the_page(isolated_db, started):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, "main")
        open_turn(db, "owner")
        _selected(db, node_id)

        page_breaks.on_break("owner", node_id, page_breaks.START)

        assert _holder(db, node_id) == ("main", None)
        assert started == []
    finally:
        db.close()


# --- a blocked page is routed again at the break -------------------------------------------------


@pytest.mark.parametrize("running", [False, True], ids=["free", "related"])
def test_a_blocked_page_goes_to_main_when_free_or_on_related_work(isolated_db, started, running):
    db = get_db()
    try:
        _artifact_id, comment, node_id = _page(db)
        _claim(db, node_id, "blocked")
        if running:
            open_turn(db, "owner")
            _selected(db, node_id)

        page_breaks.on_break("owner", node_id, page_breaks.RELEASE)

        assert _holder(db, node_id) == ("main", None)
        assert _given(db, node_id) == {"main"}
        assert started == []
        ((_id, content),) = _notes(db)
        assert content == (
            "A side run is you, copied from where you were, to work one page. "
            "Since you last started, set aside, finished or switched a task, on pages a side run of yours had or that were waiting:\n\n"
            f"Design (task “{TASK}”):\n"
            "A side run of yours on Design stopped at an account usage limit. What it wrote stays. "
            f"The page is yours now. Still open on “{TASK}”:\n"
            f'- comment {comment["id"]} on Design: "Please check this point."'
        )
    finally:
        db.close()


def test_a_blocked_page_goes_to_main_at_a_break_into_unrelated_work_and_starts_no_side_run(isolated_db, started):
    """After a stop at a limit nothing on the page starts a run; at the next break the agent takes it itself."""
    db = get_db()
    try:
        comment, page, busy = _busy(db)
        _claim(db, page, "blocked")
        open_turn(db, "owner")

        page_breaks.on_break("owner", busy, page_breaks.START)

        assert _holder(db, page) == ("main", None)
        assert started == []
        assert _given(db, page) == {"main"}
        ((_id, content),) = _notes(db)
        assert content == (
            "A side run is you, copied from where you were, to work one page. "
            "Since you last started, set aside, finished or switched a task, on pages a side run of yours had or that were waiting:\n\n"
            f"Design (task “{TASK}”):\n"
            "A side run of yours on Design stopped at an account usage limit. What it wrote stays. "
            f"The page is yours now. Still open on “{TASK}”:\n"
            f'- comment {comment["id"]} on Design: "Please check this point."'
        )
    finally:
        db.close()


def test_a_blocked_page_with_nothing_owed_is_not_taken_and_the_note_does_not_say_it_is(isolated_db, started):
    """Main takes a page only when something is owed there, so the limit line ends where nothing was taken."""
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        _claim(db, node_id, "blocked")

        page_breaks.on_break("owner", node_id, page_breaks.RELEASE)

        assert page_claims.holder(db, node_id) is None
        assert started == []
        ((_id, content),) = _notes(db)
        assert content == (
            "A side run is you, copied from where you were, to work one page. "
            "Since you last started, set aside, finished or switched a task, on pages a side run of yours had or that were waiting:\n\n"
            f"Design (task “{TASK}”):\n"
            "A side run of yours on Design stopped at an account usage limit. What it wrote stays. "
            "The page isn't yours; carry on with your task.\n"
            f"Everything on Design is answered, so you can mark “{TASK}” done now."
        )
    finally:
        db.close()


# --- an edit given to no one is taken at the break that starts the page task ---------------------


def test_an_edit_given_to_no_one_is_taken_when_main_starts_the_page_task_and_the_finish_is_allowed(
        isolated_db, started):
    db = get_db()
    try:
        artifact_id, comment, node_id = _page(db)
        _reply(db, artifact_id, comment["id"])
        edit = _person_edit(db, artifact_id)
        # Main let go of the page earlier: its edit is back to open and no run has the page.
        _claim(db, node_id, None)
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
        with pytest.raises(service.PlanError) as refused:
            _finish(db, node_id)
        assert "- an edit on Design, not checked yet" in str(refused.value)

        with write_transaction(db, scope="test_page_break_release"):
            admission.release(node_id, "test", db=db)
        _selected(db, node_id)

        assert _holder(db, node_id) == ("main", None)
        assert _given(db, node_id) >= {"main"}
        _finish(db, node_id)
        assert service._node_row(db, node_id)["state"] == "accepted"
    finally:
        db.close()


# --- one note, grouped by page, then the rows go ------------------------------------------------


def test_the_note_groups_rows_by_page_oldest_first_with_the_all_answered_line_once_per_page(
        isolated_db, started):
    db = get_db()
    try:
        artifact_id, comment, first = _page(db)
        other_doc = seed_document(db, "owner", name="Plan.md")
        add_person_comment(db, other_doc)
        second = str(feedback_nodes(db, "owner")[-1]["id"])
        _reply(db, artifact_id, comment["id"])  # the first page owes nothing now
        for node_id in (first, second):
            _claim(db, node_id, None)
        _news(db, first, "first row")
        _news(db, second, "second row")
        _news(db, first, "third row")

        page_breaks.on_break("owner", first, page_breaks.RELEASE)

        ((message_id, content),) = _notes(db)
        assert content == (
            "A side run is you, copied from where you were, to work one page. "
            "Since you last started, set aside, finished or switched a task, on pages a side run of yours had or that were waiting:\n\n"
            f"Design (task “{TASK}”):\nfirst row\nthird row\n"
            f"Everything on Design is answered, so you can mark “{TASK}” done now.\n\n"
            "Plan (task “Sam left 1 comment on Plan”):\nsecond row"
        )
        assert _news_count(db) == 0
        metadata = db.execute("SELECT metadata FROM messages WHERE id=?", (message_id,)).fetchone()[0]
        assert '"plan.page_news"' in metadata
        assert WAKE_CHIPS["plan.page_news"] == "A side run ended, or a page changed, during other work"
        assert WAKE_CHIPS["plan.side_run_progress"] == "A side run commented on or changed a page related to current work"
    finally:
        db.close()


def test_a_landed_row_is_told_under_its_own_line(isolated_db, started):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, None)
        _news(db, node_id, '- comment c1 on Design: "Fix it"', kind="landed")

        page_breaks.on_break("owner", node_id, page_breaks.RELEASE)

        ((_id, content),) = _notes(db)
        assert content.endswith(f'Design (task “{TASK}”):\nNew, waiting for you:\n- comment c1 on Design: "Fix it"')
    finally:
        db.close()


def test_a_note_nobody_could_queue_keeps_its_rows_for_the_next_break(isolated_db, started, monkeypatch):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, None)
        _news(db, node_id, "a row")
        monkeypatch.setattr(public, "append_page_news", lambda *_a, **_k: None)

        page_breaks.on_break("owner", node_id, page_breaks.RELEASE)

        assert _news_count(db) == 1
    finally:
        db.close()


def test_a_failed_queue_write_leaves_the_rows_and_is_logged_not_raised(isolated_db, started, monkeypatch, caplog):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, None)
        _news(db, node_id, "a row")

        def fails(*_args, **_kwargs):
            raise RuntimeError("queue write failed")

        monkeypatch.setattr(public, "append_page_news", fails)
        with caplog.at_level(logging.ERROR, logger="doceditor.page_breaks"):
            page_breaks.on_break("owner", node_id, page_breaks.RELEASE)

        assert _news_count(db) == 1
        (record,) = [r for r in caplog.records if r.name == "doceditor.page_breaks"]
        assert record.getMessage() == f"page break failed thread=owner node={node_id} kind=release"
    finally:
        db.close()


# --- A settled page task ---------------------------------------------------------------------------


def test_closing_the_page_task_keeps_mains_claim_until_its_turn_ends(isolated_db, started):
    """The real hook: the close's release commits and its break runs; main's claim on the settled task
    stays until main's turn ends, whose clean end checks the edits main was given."""
    from automation.plan_liveness_terminal import on_thread_turn_complete
    from automation.turn_end_effects import _record_turn_end

    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, "main")
        _selected(db, node_id)
        node = service._node_row(db, node_id)

        mutate(str(node["plan_id"]), "close_node",
               {"node_id": node_id, "expected_revision": node["revision"], "reason": "Not needed."},
               actor=OWNER, provenance="test.page_breaks", mutation_id=uuid.uuid4().hex, db=db)

        assert service._node_row(db, node_id)["state"] == service.CLOSED
        assert _holder(db, node_id) == ("main", None)
        _record_turn_end(on_thread_turn_complete, "owner", {"outcome": "completed"})
        assert _holder(db, node_id) is None
    finally:
        db.close()


def test_a_settled_page_s_blocked_row_goes_at_the_break(isolated_db, started):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, "blocked")
        node = service._node_row(db, node_id)
        mutate(str(node["plan_id"]), "close_node",
               {"node_id": node_id, "expected_revision": node["revision"], "reason": "Not needed."},
               actor=OWNER, provenance="test.page_breaks", mutation_id=uuid.uuid4().hex, db=db)
        page_breaks.on_break("owner", node_id, page_breaks.RELEASE)
        assert _holder(db, node_id) is None
    finally:
        db.close()


def test_a_settled_page_tasks_side_run_keeps_its_claim_until_it_ends(isolated_db, started):
    db = get_db()
    try:
        _artifact_id, _comment, node_id = _page(db)
        _claim(db, node_id, "fork", "fork-1")
        node = service._node_row(db, node_id)
        mutate(str(node["plan_id"]), "close_node",
               {"node_id": node_id, "expected_revision": node["revision"], "reason": "Not needed."},
               actor=OWNER, provenance="test.page_breaks", mutation_id=uuid.uuid4().hex, db=db)

        assert _holder(db, node_id) == ("fork", "fork-1")
    finally:
        db.close()
