"""Rule 3: the page task's one claim decides which run of its agent hears what lands (O4, O11, O16, O34).

Each delivery routes in the delivery's own write transaction, in rule 3's order: a run that holds
the page hears it (main now; a side run's item waits on the task), else a free agent or one on
related work takes the page with its main run, else a side run takes it with everything owed.
"""

from __future__ import annotations

import threading

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, feedback_nodes, seed_document, seed_thread
from page_claim_helpers import busy_elsewhere as _busy_elsewhere, person_reply as _person_reply
from doceditor import feedback_batches, page_claims
from infra.database import get_db
from plan_execution_helpers import open_turn

# Wakes that carry what landed on the page; the selection's own work_selected wake is not one.
_WAKES = ("SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' "
          "AND id NOT LIKE 'plan-wake:work_selected:%' AND content LIKE ?")


@pytest.fixture
def started(monkeypatch):
    """Side runs the deliveries started, by fork id, recorded once their claim committed."""
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


def _claim(db, node_id: str):
    row = page_claims.holder(db, node_id)
    return None if row is None else dict(row)


def _wakes_naming(db, node_id: str) -> list[str]:
    return [row[0] for row in db.execute(_WAKES, (f"%{node_id}%",))]


def test_a_task_just_selected_for_a_free_agent_is_main_s_without_a_wake(isolated_db, started):
    """The selection already carries the items; a wake would tell them twice."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")

        assert _claim(db, node["id"])["holder"] == "main"
        assert _wakes_naming(db, node["id"]) == []
        assert started == []
    finally:
        db.close()


def test_a_free_agent_takes_the_page_and_its_main_run_is_woken_with_what_landed(isolated_db, started):
    """O11: no running turn, so the main run takes the page; the batch is given to the wake's message."""
    db = get_db()
    try:
        artifact_id, root, nodes = _busy_elsewhere(db)
        db.execute("DELETE FROM doc_page_claims")
        db.commit()

        page = nodes["page"]["id"]
        before = _wakes_naming(db, page)

        reply = _person_reply(db, artifact_id, root["id"])

        assert _claim(db, page)["holder"] == "main"
        (wake,) = set(_wakes_naming(db, page)) - set(before)
        given = db.execute(
            """SELECT b.given_message_id FROM doc_feedback_batches b
               JOIN doc_feedback_batch_items i ON i.batch_id=b.id WHERE i.comment_id=?""",
            (reply["id"],),
        ).fetchone()[0]
        assert given == wake
        assert started == []
    finally:
        db.close()


def test_an_agent_on_unrelated_work_hands_the_page_to_one_side_run_with_everything_owed(isolated_db, started):
    """O4: running on unrelated work, so a side run takes the page and is given every owed batch."""
    db = get_db()
    try:
        artifact_id, root, nodes = _busy_elsewhere(db)
        page = nodes["page"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        open_turn(db, "owner")
        before = _wakes_naming(db, page)

        _person_reply(db, artifact_id, root["id"])

        claim = _claim(db, page)
        assert claim["holder"] == "fork" and claim["fork_id"]
        assert started == [claim["fork_id"]]
        runs = {row[0] for row in db.execute(
            "SELECT given_run FROM doc_feedback_batches WHERE delivered_node_id=?", (page,))}
        assert runs == {claim["fork_id"]}
        assert _wakes_naming(db, page) == before
    finally:
        db.close()


def test_an_agent_on_related_work_takes_the_page_with_its_main_run(isolated_db, started):
    """Rule 3 order 2: its selection is the page task, so main takes the page and hears it now."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        root, _ = add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        db.execute("DELETE FROM doc_page_claims")
        db.commit()
        open_turn(db, "owner")

        _person_reply(db, artifact_id, root["id"])

        assert _claim(db, node["id"])["holder"] == "main"
        assert len(_wakes_naming(db, node["id"])) == 1
        assert started == []
    finally:
        db.close()


def test_while_a_side_run_holds_the_page_an_item_waits_and_unrelated_main_gets_one_news_row(isolated_db, started):
    """Before side runs take input mid-run, the item stays on the task; main reads it at its next break."""
    db = get_db()
    try:
        artifact_id, root, nodes = _busy_elsewhere(db)
        page = nodes["page"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        open_turn(db, "owner")
        _person_reply(db, artifact_id, root["id"])
        fork_id = _claim(db, page)["fork_id"]
        before = _wakes_naming(db, page)

        reply = _person_reply(db, artifact_id, root["id"])

        assert _claim(db, page)["fork_id"] == fork_id
        assert started == [fork_id]
        (news,) = db.execute("SELECT kind,text FROM doc_page_news WHERE node_id=?", (page,)).fetchall()
        assert news["kind"] == "landed" and reply["id"] in news["text"]
        assert _wakes_naming(db, page) == before
    finally:
        db.close()


def test_a_side_run_s_page_writes_no_news_row_for_main_on_related_work(isolated_db, started):
    """MAP 3.4 and O34 limit 2: main on related work stays a side run's page; no news row, no wake."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        root, _ = add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        db.execute("UPDATE doc_page_claims SET holder='fork', fork_id='fork-1' WHERE node_id=?", (node["id"],))
        db.commit()
        open_turn(db, "owner")

        _person_reply(db, artifact_id, root["id"])

        assert _claim(db, node["id"])["fork_id"] == "fork-1"
        assert db.execute("SELECT COUNT(*) FROM doc_page_news").fetchone()[0] == 0
        assert _wakes_naming(db, node["id"]) == []
        assert started == []
    finally:
        db.close()


def test_a_blocked_page_keeps_the_item_on_the_task_for_the_next_break(isolated_db, started):
    """O16: no run holds a blocked page and none may start; the item waits and main hears it at its break."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        root, _ = add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        db.execute("UPDATE doc_page_claims SET holder='blocked', fork_id=NULL WHERE node_id=?", (node["id"],))
        db.commit()

        _person_reply(db, artifact_id, root["id"])

        assert _claim(db, node["id"])["holder"] == "blocked"
        assert db.execute("SELECT kind FROM doc_page_news").fetchall()[0][0] == "landed"
        assert _wakes_naming(db, node["id"]) == []
        assert started == []
    finally:
        db.close()


def test_a_take_lost_to_another_writer_routes_to_the_run_that_won(isolated_db, started, monkeypatch):
    """The take is one INSERT ... ON CONFLICT DO NOTHING: the loser re-reads the row and goes to its holder."""
    db = get_db()
    try:
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        root, _ = add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        real, misses = page_claims.holder, []

        def stale_first_read(connection, node_id):
            if not misses:
                misses.append(node_id)
                return None
            return real(connection, node_id)

        monkeypatch.setattr(page_claims, "holder", stale_first_read)
        _person_reply(db, artifact_id, root["id"])

        assert misses == [node["id"]]
        assert db.execute("SELECT COUNT(*) FROM doc_page_claims").fetchone()[0] == 1
        assert len(_wakes_naming(db, node["id"])) == 1
    finally:
        db.close()


def test_two_deliveries_at_once_take_one_claim_and_start_at_most_one_side_run(isolated_db, started):
    """MAP 3.1: deliveries serialize on the write lock; the second finds the first's claim and goes to it."""
    db = get_db()
    try:
        artifact_id, root, nodes = _busy_elsewhere(db)
        page = nodes["page"]["id"]
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
        open_turn(db, "owner")
        pending = []
        for _ in range(2):
            _row, feedback = add_comment(db, artifact_id, author_kind="user", author_id=None, author="Steve",
                                         parent_id=root["id"])
            pending.append(feedback["batch_ids"])
    finally:
        db.close()
    errors: list[BaseException] = []
    gate = threading.Barrier(2)

    def deliver(batch_ids):
        connection = get_db()
        try:
            gate.wait()
            feedback_batches.deliver_person_comment(connection, batch_ids, artifact_id)
        except BaseException as error:  # surfaced below
            errors.append(error)
        finally:
            connection.close()

    workers = [threading.Thread(target=deliver, args=(ids,)) for ids in pending]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert errors == []
    db = get_db()
    try:
        assert db.execute("SELECT COUNT(*) FROM doc_page_claims WHERE node_id=?", (page,)).fetchone()[0] == 1
        assert started == [_claim(db, page)["fork_id"]]
    finally:
        db.close()
