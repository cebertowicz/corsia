"""A comment side run's clean end marks its page task done when it left nothing there owed, in the release's
own transaction; anything still owed, a failed run, a stopped plan or a review fork's end leaves it open."""

from __future__ import annotations

from pathlib import Path

import pytest

from doc_feedback_helpers import add_person_comment, deliver_person_comment, feedback_nodes
from doceditor import feedback_batch_edits, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import person_reply, side_run_page
from plan_execution_helpers import agent_watch, armed_watch
from plans import public
from prompts import comment_side_run as text

WAKES = "SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'"


@pytest.fixture
def db(isolated_db, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    connection = get_db()
    yield connection
    connection.close()


def _answer_all(db, page: str) -> None:
    """The run answered every comment on the page (each item's answer is recorded on it)."""
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
               "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
    db.commit()


def _release(db, fork_id: str, *, settle: bool = True, follow_ups=()) -> None:
    with write_transaction(db, scope="test_side_run_settle") as connection:
        page_claims.release_side_run(connection, fork_id, note=None, writes=1, follow_ups=follow_ups, settle=settle)


def _state(db, node_id: str) -> str:
    return public.get_node(node_id, db=db).state


def _news(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT text FROM doc_page_news WHERE node_id=? AND kind='side_run'", (page,))]


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_settle_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def test_a_clean_end_that_left_nothing_owed_marks_the_task_done_and_says_so_in_its_one_row(db):
    """(a) The news row is the only word main gets: no wake is written."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    wakes = db.execute(WAKES).fetchone()[0]

    _release(db, fork_id)

    assert _state(db, page) in public.TERMINAL_STATES
    events = db.execute("SELECT provenance FROM plan_node_events WHERE node_id=? AND new_state=?",
                        (page, _state(db, page))).fetchall()
    assert {row[0] for row in events} == {"document.side_run"}
    doc = public.artifact_name(db, artifact_id)
    (news,) = _news(db, page)
    assert news.endswith("\n" + text.SIDE_RUN_SETTLED.format(page=doc))
    assert text.SIDE_RUN_SETTLED.format(page=doc) == (
        f"Your side run on {doc} answered everything there and marked its task done. "
        "A new comment there starts a new task.")
    assert db.execute(WAKES).fetchone()[0] == wakes
    assert page_claims.holder(db, page) is None


@pytest.mark.parametrize("note", [None, "Answered both."])
def test_the_settle_marks_its_plan_s_status_owed_like_every_plan_write(db, note, monkeypatch):
    """The settle goes through the plan write transaction, so its plan's status is marked owed and drained."""
    from plans import status_drain

    _artifact, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    plan_id = public.get_node(page, db=db).plan_id
    drained: list[str] = []
    monkeypatch.setattr(status_drain, "drain", lambda _db, ids: drained.extend(ids))
    db.execute("DELETE FROM plan_status_dirty")
    db.commit()

    with write_transaction(db, scope="test_side_run_settle") as connection:
        page_claims.release_side_run(connection, fork_id, note=note, writes=1, settle=True)

    assert _state(db, page) in public.TERMINAL_STATES
    dirty = [str(row[0]) for row in db.execute("SELECT plan_id FROM plan_status_dirty")]
    assert plan_id in dirty or plan_id in drained


def test_the_settle_commits_in_one_write_with_the_release(db):
    """Nested in the release's transaction, the settle commits nothing of its own: when the release rolls
    back, the task is still open and the side run still holds the page."""
    _artifact, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)

    with pytest.raises(RuntimeError, match="after the settle"):
        with write_transaction(db, scope="test_side_run_settle") as connection:
            page_claims.release_side_run(connection, fork_id, note=None, writes=1, settle=True)
            assert _state(connection, page) in public.TERMINAL_STATES
            raise RuntimeError("after the settle")

    assert _state(db, page) not in public.TERMINAL_STATES
    claim = page_claims.holder(db, page)
    assert claim is not None and claim["holder"] == page_claims.FORK and claim["fork_id"] == fork_id


def _related_page(db) -> tuple[str, str]:
    """The page task is held by side run fork-1 while main runs a turn with that task selected."""
    from doc_feedback_helpers import seed_document, seed_thread
    from plan_execution_helpers import open_turn

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    db.execute("UPDATE doc_page_claims SET holder='fork', fork_id='fork-1' WHERE node_id=?", (page,))
    db.commit()
    open_turn(db, "owner")
    assert page_claims.main_state(db, "owner", page) == page_claims.RELATED
    return artifact_id, page


def _progress(db) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:side_run_progress:%'")]


def test_main_on_related_work_hears_the_settle_in_its_progress_note_and_gets_no_row(db):
    """Main's state is read before the settle: a done task is related to nothing, so read after it,
    main would look unrelated and the end would go to a news row instead of the note main is reading."""
    from doceditor import side_run_progress

    artifact_id, page = _related_page(db)
    with write_transaction(db, scope="test_settle_step") as connection:
        assert side_run_progress.on_step(connection, "fork-1", text.STEP_COMMENTED)
    _answer_all(db, page)

    _release(db, "fork-1")

    assert _state(db, page) in public.TERMINAL_STATES
    doc = public.artifact_name(db, artifact_id)
    (progress,) = _progress(db)
    assert progress.endswith(f"- finished.\n{text.SIDE_RUN_SETTLED.format(page=doc)}")
    assert _news(db, page) == []


def test_a_settle_main_can_no_longer_be_woken_for_still_reaches_it_as_one_row(db):
    """With no unread note to add to and nothing left to do in the plan, a new note is refused as
    stale; the end and the settle wait in one news row for main's next break instead."""
    artifact_id, page = _related_page(db)
    _answer_all(db, page)

    _release(db, "fork-1")

    assert _state(db, page) in public.TERMINAL_STATES
    assert _progress(db) == []
    (news,) = _news(db, page)
    assert news.endswith("\n" + text.SIDE_RUN_SETTLED.format(page=public.artifact_name(db, artifact_id)))


@pytest.mark.parametrize("owed", ["comment", "edit", "never_given"])
def test_anything_still_owed_leaves_the_task_open(db, owed):
    """(b) An unanswered comment, an edit main hasn't checked, or a batch that landed and was never given."""
    artifact_id, root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    if owed == "comment":
        db.execute("UPDATE doc_feedback_batch_items SET answered_at=NULL WHERE batch_id IN "
                   "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=? AND given_run=?)", (page, fork_id))
        db.commit()
    elif owed == "edit":
        edit = _person_edit(db, artifact_id)
        db.execute("UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL WHERE id=?", (edit,))
        db.commit()
    else:
        person_reply(db, artifact_id, root["id"])  # lands while the run holds the page, never given to it

    _release(db, fork_id)

    assert _state(db, page) not in public.TERMINAL_STATES
    assert all(text.SIDE_RUN_SETTLED.split("{")[0] not in news for news in _news(db, page))


@pytest.mark.parametrize("state", ["forked", "handed_back", "failed"])
def test_an_open_review_on_the_task_leaves_it_open(db, state):
    """(b) A review still open on the page task, whether its pass runs, was handed back or failed back to its
    reviewer, keeps a clean end with every comment answered from marking the task done."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    (reviewer,) = db.execute("SELECT id FROM threads ORDER BY id LIMIT 1").fetchone()
    db.execute("INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,reviewer_thread_id,"
               "client_ids,state,node_id,created_at) VALUES ('review-1',?,'user','u',?,'[]',?,?,'t')",
               (artifact_id, reviewer, state, page))
    db.commit()

    _release(db, fork_id)

    assert _state(db, page) not in public.TERMINAL_STATES
    assert all(text.SIDE_RUN_SETTLED.split("{")[0] not in news for news in _news(db, page))


@pytest.mark.parametrize("at_limit", [False, True])
def test_a_failed_or_limited_run_never_marks_the_task_done(db, at_limit):
    """(c)"""
    _artifact, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)

    with write_transaction(db, scope="test_settle_fail") as connection:
        page_claims.fail_side_run(connection, fork_id, at_limit=at_limit)

    assert _state(db, page) not in public.TERMINAL_STATES


def test_a_paused_plan_gets_the_note_and_the_task_stays_open(db):
    """(d) The note says what happened, then who acts and how; the end row doesn't claim it was marked done."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    plan_id = public.get_node(page, db=db).plan_id
    db.execute("UPDATE plans SET state='paused' WHERE id=?", (plan_id,))
    db.commit()

    _release(db, fork_id)

    assert _state(db, page) not in public.TERMINAL_STATES
    doc = public.artifact_name(db, artifact_id)
    assert public.get_node(page, db=db).description.endswith(
        f"Your side run answered everything on {doc}, but this task was paused, held or waiting on a watch "
        "at the time, so it wasn't marked done. Mark it done once that ends.")
    assert all("marked its task done" not in news for news in _news(db, page))


def test_an_armed_watch_gets_the_note_and_leaves_the_task_open(db):
    """(d) The watch is its owner's to end, so the settle answers False and the release's
    own writes still commit with it instead of rolling the whole transaction back."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    doc = public.artifact_name(db, artifact_id)
    agent_watch(db, page)
    armed = dict(armed_watch(db, page))

    with write_transaction(db, scope="test_settle_watch") as connection:
        assert public.settle_side_run_node(connection, page, page=doc) is False

    _release(db, fork_id)

    assert page_claims.holder(db, page) is None  # the release committed with the settle in it
    assert _state(db, page) not in public.TERMINAL_STATES
    assert public.get_node(page, db=db).description.count(
        f"Your side run answered everything on {doc}, but this task was paused, held or waiting on a watch "
        "at the time, so it wasn't marked done. Mark it done once that ends.") == 1
    assert all("marked its task done" not in news for news in _news(db, page))
    assert dict(armed_watch(db, page)) == armed


def test_a_page_name_with_braces_reaches_the_paused_note_whole(db):
    _artifact, _root, page, _fork_id = side_run_page(db)
    db.execute("UPDATE plans SET state='paused' WHERE id=?", (public.get_node(page, db=db).plan_id,))
    db.commit()

    with write_transaction(db, scope="test_settle_braces") as connection:
        assert public.settle_side_run_node(connection, page, page="Plan {v2}") is False

    assert public.get_node(page, db=db).description.endswith(
        "Your side run answered everything on Plan {v2}, but this task was paused, held or waiting on a watch "
        "at the time, so it wasn't marked done. Mark it done once that ends.")


def test_after_the_task_is_done_a_new_comment_starts_a_new_task(db):
    """(e) The done task takes nothing more: the person's next comment opens a new task."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    _release(db, fork_id)
    assert _state(db, page) in public.TERMINAL_STATES

    add_person_comment(db, artifact_id)

    (landed,) = db.execute("SELECT delivered_node_id FROM doc_feedback_batches WHERE artifact_id=? "
                           "ORDER BY created_at DESC, id DESC LIMIT 1", (artifact_id,)).fetchone()
    assert landed and landed != page
    assert _state(db, landed) not in public.TERMINAL_STATES


def test_a_review_fork_s_release_never_marks_the_task_done(db):
    """(g) A review fork lets go through the same release without settling; its submit settles its review."""
    _artifact, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)

    _release(db, fork_id, settle=False)

    assert _state(db, page) not in public.TERMINAL_STATES
    assert db.execute("SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND provenance='document.side_run' "
                      "AND event='state_changed'", (page,)).fetchone()[0] == 0


def _wakes(db, kind: str) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE ?", (f"plan-wake:{kind}:%",))]


def _free_page(db) -> tuple[str, str]:
    """The agent's only task is the page task, held by side run fork-1, and main runs no turn."""
    from doc_feedback_helpers import seed_document, seed_thread

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    db.execute("UPDATE doc_page_claims SET holder='fork', fork_id='fork-1' WHERE node_id=?", (page,))
    db.commit()
    assert page_claims.main_state(db, "owner", page) == page_claims.FREE
    return artifact_id, page


def test_a_clean_settle_with_main_free_and_nothing_next_wakes_main_for_nothing(db):
    """The side run is main's own fork: main hears the settle in the news row, never as a task
    closed by another actor."""
    _artifact_id, page = _free_page(db)
    _answer_all(db, page)
    before = db.execute(WAKES).fetchone()[0]

    _release(db, "fork-1")

    assert _state(db, page) in public.TERMINAL_STATES
    assert _wakes(db, "task_closed") == []
    assert db.execute(WAKES).fetchone()[0] == before
    assert len(_news(db, page)) == 1


def _next_task(db, page: str) -> str:
    """A second task in the page task's plan, ready to be given to main once its slot is free."""
    from plans import service

    following = service.add_node(public.get_node(page, db=db).plan_id, kind="task", title="Ship it",
                                 acceptance_criteria="Shipped", db=db).id
    service.transition_node(following, "active", db=db)
    db.commit()
    assert page_claims.main_state(db, "owner", page) == page_claims.FREE
    return following


def test_a_clean_settle_that_gives_main_its_next_task_wakes_it_once_for_that_task(db):
    _artifact_id, page = _free_page(db)
    following = _next_task(db, page)
    _answer_all(db, page)
    selected = set(_wakes(db, "work_selected"))

    _release(db, "fork-1")

    assert _state(db, page) in public.TERMINAL_STATES
    assert _wakes(db, "task_closed") == []
    (woken,) = set(_wakes(db, "work_selected")) - selected
    assert woken.startswith(f"plan-wake:work_selected:{following}:")


def test_any_other_settle_still_tells_the_executor_its_task_was_closed(db):
    """The default: a review's settle is someone else's act, so the task's executor hears it."""
    from plans import review_requests

    _artifact_id, page = _free_page(db)
    _next_task(db, page)  # work left in the plan keeps the closed wake current
    with write_transaction(db, scope="test_settle_default") as connection:
        review_requests.settle_node(connection, page, evidence="Reviewed.", provenance="document.review",
                                    verified_by="system:document.review", stopped_note="{evidence}",
                                    stopped_event="review_settle_while_stopped")

    assert _state(db, page) in public.TERMINAL_STATES
    assert len(_wakes(db, "task_closed")) == 1
