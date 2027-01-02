"""Who hears a page task's open items when a run lets go of the page, and when a wake that carried them is
cancelled: a free agent is woken once with everything the task owes; a busy one is routed as before."""

from __future__ import annotations

from pathlib import Path

import pytest

from doc_feedback_helpers import add_person_comment, deliver_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_answered, feedback_batch_edits, feedback_batches, page_breaks, page_claims, page_wakes, side_run_progress
from infra.database import get_db, write_transaction
from page_claim_helpers import busy_elsewhere, person_reply, side_run_page
from plan_execution_helpers import finish_turn, open_turn
from plans import public
from prompts import comment_side_run as text

WAKES = "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'"


@pytest.fixture
def db(isolated_db, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    connection = get_db()
    connection.started = started
    yield connection
    connection.close()


def _wakes(db) -> set[str]:
    return {str(row[0]) for row in db.execute(WAKES)}


def _news(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,))]


def _given(db, page: str) -> dict[str, tuple]:
    """Each batch the page task owes, with the run and the wake it was given in."""
    return {batch: tuple(db.execute("SELECT given_run, given_message_id FROM doc_feedback_batches WHERE id=?",
                                    (batch,)).fetchone()) for batch in feedback_answered.owed_batches(db, page)}


def _free_side_run(db) -> tuple[str, str, str]:
    """A side run holds the page with two batches it was given, the person's comment and reply; then the
    owner's turn on unrelated work ends, so main is free. Returns the artifact, the page task and the run."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    finish_turn(db, "turn-1")
    assert page_claims.main_state(db, "owner", page) == page_claims.FREE
    assert len(_given(db, page)) == 2
    return artifact_id, page, fork_id


def _one_wake(db, before: set[str]) -> tuple[str, str]:
    (wake,) = _wakes(db) - before
    return wake, str(db.execute("SELECT content FROM messages WHERE id=?", (wake,)).fetchone()[0])


def _answer_all(db, page: str) -> None:
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
               "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
    db.commit()


def _person_edit(db, artifact_id: str) -> str:
    with write_transaction(db, scope="test_flow_edit") as connection:
        batch_id = feedback_batch_edits.record_edit(
            connection, artifact_id=artifact_id, recipient_id="owner", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/Design.md"), before=b"old\n", after=b"new\n",
        )
    deliver_person_comment(db, [batch_id], artifact_id)
    return batch_id


def test_an_edit_whose_wake_was_cancelled_while_the_plan_was_paused_is_given_when_the_task_starts_again(db):
    """Main holds the page while free; the person's edit goes out in a wake; the plan is paused, so the
    claim cancels that wake before any turn takes it. The start after the resume gives main the edit,
    so its finish is not refused for an edit that is 'in a message for your next turn'."""
    from infra.queued_input_settlement import still_claimable
    from plans.feedback_join import refuse_unanswered_finish

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    batch = _person_edit(db, artifact_id)
    message_id = db.execute("SELECT given_message_id FROM doc_feedback_batches WHERE id=?", (batch,)).fetchone()[0]
    assert message_id is not None
    plan_id = public.get_node(page, db=db).plan_id
    db.execute("UPDATE plans SET state='paused' WHERE id=?", (plan_id,))
    db.commit()
    with write_transaction(db, scope="test_flow_claim") as connection:
        rows = connection.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchall()
        assert still_claimable(connection, "owner", rows) == []
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()[0] == "cancelled"
    db.execute("UPDATE plans SET state='active' WHERE id=?", (plan_id,))
    db.commit()
    _answer_all(db, page)

    page_breaks.on_break("owner", page, page_breaks.START)

    refuse_unanswered_finish(db, page, "mark_done")


def test_a_real_pause_and_resume_start_the_page_task_again_and_give_the_cancelled_edit(db, monkeypatch):
    """The same through the plan's own pause and resume: the pause releases the page task, the resume
    reselects it, and that selection's start is the break that gives main the edit."""
    from infra.queued_input_settlement import still_claimable
    from plans import lifecycle
    from plans.feedback_join import refuse_unanswered_finish

    breaks: list[tuple[str, str]] = []
    real_break = page_breaks.on_break

    def on_break(executor, node_id, kind):
        breaks.append((node_id, kind))
        real_break(executor, node_id, kind)

    monkeypatch.setattr(page_breaks, "on_break", on_break)

    def move(plan_id: str, state: str) -> None:
        revision = int(db.execute("SELECT revision FROM plans WHERE id=?", (plan_id,)).fetchone()[0])
        with write_transaction(db, scope="test_flow_plan_state") as connection:
            lifecycle.transition(plan_id, state, expected_revision=revision, actor_id="owner",
                                 provenance="test", causing_executor="owner", db=connection)

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    plan_id = public.get_node(page, db=db).plan_id
    assert db.execute("SELECT 1 FROM plan_node_attempts WHERE node_id=? AND released_at IS NULL",
                      (page,)).fetchone() is not None
    batch = _person_edit(db, artifact_id)
    message_id = db.execute("SELECT given_message_id FROM doc_feedback_batches WHERE id=?", (batch,)).fetchone()[0]
    move(plan_id, "paused")
    with write_transaction(db, scope="test_flow_claim") as connection:
        rows = connection.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchall()
        assert still_claimable(connection, "owner", rows) == []
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()[0] == "cancelled"
    breaks.clear()

    move(plan_id, "active")

    assert (page, page_breaks.START) in breaks
    _answer_all(db, page)
    refuse_unanswered_finish(db, page, "mark_done")


def test_a_side_run_failing_while_main_is_free_wakes_main_once_with_every_batch_the_task_owes(db):
    """Main takes the page and hears it now in one wake that opens with the run's end, instead of a row
    it would read only at a break that may never come."""
    artifact_id, page, fork_id = _free_side_run(db)
    before = _wakes(db)

    with write_transaction(db, scope="test_flow_fail") as connection:
        assert page_claims.fail_side_run(connection, fork_id, at_limit=False)

    wake, content = _one_wake(db, before)
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    assert set(_given(db, page).values()) == {(None, wake)}
    doc = public.artifact_name(db, artifact_id)
    assert content.startswith(f"A side run of yours on {doc} stopped before it finished. What it wrote stays.\n\n")
    assert _news(db, page) == []


def test_a_side_run_ending_with_items_open_while_main_is_free_wakes_main_with_every_batch_the_task_owes(db):
    """Not only a batch that landed while the run held the page: what the run was given and left open too."""
    _artifact, page, fork_id = _free_side_run(db)
    before = _wakes(db)

    with write_transaction(db, scope="test_flow_release") as connection:
        assert page_claims.release_side_run(connection, fork_id, note=None, writes=0) == page_claims.MAIN

    wake, _content = _one_wake(db, before)
    assert set(_given(db, page).values()) == {(None, wake)}


def test_a_free_main_hears_a_side_run_s_end_in_the_one_wake_and_gets_no_row(db):
    artifact_id, page, fork_id = _free_side_run(db)
    before = _wakes(db)

    with write_transaction(db, scope="test_flow_release") as connection:
        page_claims.release_side_run(connection, fork_id, note="Left the intro.", writes=1)

    _wake, content = _one_wake(db, before)
    # The end lists nothing still open: the wake it opens carries every open item.
    end = text.side_run_news(doc=public.artifact_name(db, artifact_id), task=side_run_progress.task_title(db, page),
                             answered=0, comments=2, checked=0, writes=1, open_lines="", note="Left the intro.")
    assert content.startswith(f"{end}\n\n")
    assert _news(db, page) == []


def _kill_batch_wake(db, page: str, dead: str) -> tuple[str, str]:
    """The page task's one batch, with its wake cancelled or failed; returns the batch and the dead wake."""
    (batch,) = feedback_answered.owed_batches(db, page)
    wake = db.execute("SELECT given_message_id FROM doc_feedback_batches WHERE id=?", (batch,)).fetchone()[0]
    assert wake is not None
    db.execute("UPDATE messages SET delivery_state=? WHERE id=?", (dead, wake))
    db.commit()
    return batch, wake


def _queued_for_owner(db, message_id: str) -> bool:
    row = db.execute("SELECT thread_id, delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()
    return row is not None and tuple(row) == ("owner", "queued")


@pytest.mark.parametrize("dead", ["cancelled", "failed"])
def test_a_free_main_is_woken_again_with_a_batch_whose_only_wake_is_dead_when_a_side_run_lets_go(db, dead):
    """A wake's identity is its batches, so a run holding the same batch alone lets go into that dead wake's
    id: main is woken again, in a live wake named by the dead one, and given the batch in it."""
    artifact_id, _root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    batch, wake = _kill_batch_wake(db, page, dead)
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
    db.commit()
    with write_transaction(db, scope="test_flow_dead_wake_take") as connection:
        assert page_claims.take(connection, page, "owner", page_claims.FORK, "fork-dead-wake")
        feedback_answered.give(connection, [batch], run="fork-dead-wake")
    assert page_claims.main_state(db, "owner", page) == page_claims.FREE

    with write_transaction(db, scope="test_flow_dead_wake_release") as connection:
        assert page_claims.release_side_run(connection, "fork-dead-wake", note=None, writes=0) == page_claims.MAIN

    run, message_id = _given(db, page)[batch]
    assert message_id != wake and _queued_for_owner(db, message_id), (run, message_id)
    assert run != feedback_answered.MAIN


@pytest.mark.parametrize("dead", ["cancelled", "failed"])
def test_waking_main_again_for_a_dead_wake_is_one_wake_however_often_it_is_asked(db, dead):
    """The re-wake is named by the dead wake, so asking again returns it and writes nothing more; once it
    dies too, the next ask writes one more, named by it."""
    artifact_id, _root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    batch, wake = _kill_batch_wake(db, page, dead)
    landed = page_wakes.owed(db, page)

    with write_transaction(db, scope="test_flow_rewake_1") as connection:
        first = page_wakes.wake_main(connection, page, landed)
    before = _wakes(db)
    with write_transaction(db, scope="test_flow_rewake_2") as connection:
        assert page_wakes.wake_main(connection, page, landed) == first
    assert first is not None and first != wake and _queued_for_owner(db, first)
    assert _wakes(db) == before

    db.execute("UPDATE messages SET delivery_state=? WHERE id=?", (dead, first))
    db.commit()
    with write_transaction(db, scope="test_flow_rewake_3") as connection:
        third = page_wakes.wake_main(connection, page, landed)
    assert third not in (None, wake, first) and _queued_for_owner(db, third)
    assert _given(db, page)[batch][1] == third


@pytest.mark.parametrize("dead", ["cancelled", "failed"])
def test_a_batch_whose_dead_wake_can_t_be_written_again_is_given_to_main_by_name(db, dead):
    """When main can't take a re-wake (here it has no model), the batch is still given to it by name, so its
    finish is never refused for a batch no turn will take."""
    artifact_id, _root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    batch, _wake = _kill_batch_wake(db, page, dead)
    db.execute("UPDATE threads SET model='' WHERE id='owner'")
    db.commit()
    before = _wakes(db)

    with write_transaction(db, scope="test_flow_rewake_none") as connection:
        assert page_wakes.wake_or_give(connection, page, page_wakes.owed(connection, page)) is False

    assert _wakes(db) == before
    assert _given(db, page)[batch][0] == feedback_answered.MAIN


def test_a_page_main_took_while_free_goes_to_a_side_run_once_main_is_on_unrelated_work(db):
    """Main took the page while free and then started unrelated work with no break between: what lands next
    starts a side run with it, and main is not woken mid-work. Main's page wake, never taken, is cancelled with
    its row kept, so the agent sees the first batch in the side run only."""
    artifact_id, root, nodes = busy_elsewhere(db)
    page = nodes["page"]["id"]
    db.execute("DELETE FROM doc_page_claims")
    db.commit()
    first = person_reply(db, artifact_id, root["id"])
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    first_wake = db.execute(
        "SELECT b.given_message_id FROM doc_feedback_batches b JOIN doc_feedback_batch_items i ON i.batch_id=b.id "
        "WHERE i.comment_id=?", (first["id"],)).fetchone()[0]
    assert first_wake is not None
    open_turn(db, "owner")
    assert page_claims.main_state(db, "owner", page) == page_claims.UNRELATED
    before = _wakes(db)

    reply = person_reply(db, artifact_id, root["id"])

    claim = page_claims.holder(db, page)
    assert claim["holder"] == page_claims.FORK and db.started == [claim["fork_id"]]
    assert _wakes(db) - before == set()
    batch = db.execute("SELECT batch_id FROM doc_feedback_batch_items WHERE comment_id=?", (reply["id"],)).fetchone()
    given = db.execute("SELECT given_run FROM doc_feedback_batches WHERE id=?", (batch[0],)).fetchone()[0]
    assert given == claim["fork_id"]
    assert set(_given(db, page).values()) == {(claim["fork_id"], None)}
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (first_wake,)).fetchone()[0] == "cancelled"
