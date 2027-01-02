"""Health records are durable facts of page claims and delivered comments."""

import json

import pytest

from doc_feedback_helpers import add_comment, deliver_person_comment, seed_document, seed_thread
from doceditor import feedback_answered, feedback_batches, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import person_reply, side_run_page
from test_doc_review_page_routing import _busy, _page, request, review_env  # noqa: F401
from plan_execution_helpers import open_turn


@pytest.fixture
def db(isolated_db, monkeypatch):
    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork: None)
    connection = get_db()
    yield connection
    connection.close()


def events(db, name):
    rows = db.execute("SELECT ts, attributes FROM outcome_events WHERE event_name=?", (name,)).fetchall()
    return [(row[0], json.loads(row[1])) for row in rows]


@pytest.mark.parametrize("how", ["clean", "out_of_time", "usage_limit", "failed", "interrupted", "not_started"])
def test_claim_end_records_one_outcome(db, how):
    _artifact, _root, page, fork_id = side_run_page(db)
    with write_transaction(db, scope="test_health_end") as connection:
        if how == "clean":
            page_claims.release_side_run(connection, fork_id, note=None, writes=0)
        else:
            page_claims.fail_side_run(connection, fork_id, at_limit=how == "usage_limit",
                                      no_copy=how == "not_started", how=how)
    rows = events(db, "document.side_run.ended")
    assert len(rows) == 1
    attrs = rows[0][1]
    assert attrs["run_id"] == fork_id
    assert attrs["task_id"] == page
    assert attrs["how"] == how
    # The wrap-up line ships: none of these runs heard it, so each records false.
    assert attrs["wrapped_up"] == "false"
    assert attrs["minutes_claimed"] >= 0
    assert not ({"text", "name", "path", "tokens", "cost"} & attrs.keys())
    with write_transaction(db, scope="test_health_retry") as connection:
        page_claims.release_side_run(connection, fork_id, note=None, writes=0)
    assert len(events(db, "document.side_run.ended")) == 1


def test_no_claim_does_not_record_review_and_record_rolls_back(db):
    _artifact, _root, page, fork_id = side_run_page(db)
    with pytest.raises(RuntimeError, match="rollback"):
        with write_transaction(db, scope="test_health_rollback") as connection:
            page_claims.release_side_run(connection, fork_id, note=None, writes=0)
            assert len(events(connection, "document.side_run.ended")) == 1
            raise RuntimeError("rollback")
    assert not events(db, "document.side_run.ended")
    assert page_claims.holder(db, page)["fork_id"] == fork_id
    with write_transaction(db, scope="test_health_no_claim") as connection:
        page_claims.release_side_run(connection, "review-without-claim", note=None, writes=0)
    assert not events(db, "document.side_run.ended")


def test_duplicate_end_writer_is_ignored(db):
    from doceditor import health_records

    _artifact, _root, page, _fork_id = side_run_page(db)
    claim = page_claims.holder(db, page)
    with write_transaction(db, scope="test_health_duplicate") as connection:
        health_records.end(connection, claim, "clean")
        health_records.end(connection, claim, "clean")
    assert len(events(db, "document.side_run.ended")) == 1
    assert db.execute("SELECT n FROM outcome_event_counters WHERE counter='duplicate_ignored' "
                      "AND event_name='document.side_run.ended'").fetchone()[0] == 1


def test_review_claim_and_claimless_review(review_env):
    db, artifact = review_env
    claimless = request(db, artifact)
    with write_transaction(db, scope="test_health_claimless_review") as connection:
        page_claims.release_side_run(connection, claimless["fork_id"], note=None, writes=0)
    assert not events(db, "document.side_run.ended")


def test_review_with_page_claim_records_one_end(review_env):
    db, artifact = review_env
    _busy(db)
    page, _root = _page(db, artifact)
    open_turn(db, "reviewer")
    review = request(db, artifact)
    assert page_claims.holder(db, page)["fork_id"] == review["fork_id"]
    with write_transaction(db, scope="test_health_claimed_review") as connection:
        page_claims.release_side_run(connection, review["fork_id"], note=None, writes=0)
        page_claims.release_side_run(connection, review["fork_id"], note=None, writes=0)
    (row,) = events(db, "document.side_run.ended")
    assert row[1]["run_id"] == review["fork_id"]
    assert row[1]["task_id"] == page
    assert row[1]["started_by"] == "agent"


def _review_holding_page(review_env, monkeypatch):
    from doceditor import page_reviews

    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork: None)
    monkeypatch.setattr(page_reviews, "start_review_run", lambda _fork: None)
    db, artifact = review_env
    _busy(db)
    page, _root = _page(db, artifact)
    open_turn(db, "reviewer")
    review = request(db, artifact)
    assert page_claims.holder(db, page)["fork_id"] == review["fork_id"]
    return db, page, review


@pytest.mark.parametrize(("reason", "how"), [
    ("interrupted", "interrupted"),
    ("time_limit", "out_of_time"),
    ("limit", "failed"),
    ("usage_limit", "usage_limit"),
    ("missing_credentials", "not_started"),
    ("binary_resolution", "not_started"),
    ("provider_error:RuntimeError", "failed"),
])
def test_review_fork_end_records_how_it_ended(review_env, monkeypatch, reason, how):
    from doceditor import review_requests

    db, page, review = _review_holding_page(review_env, monkeypatch)
    review_requests.escalate_fork(db, review["id"], reason=reason)
    (row,) = events(db, "document.side_run.ended")
    assert (row[1]["run_id"], row[1]["task_id"], row[1]["how"]) == (review["fork_id"], page, how)
    assert row[1]["started_by"] == "agent"


def test_review_fork_restart_records_interrupted(review_env, monkeypatch):
    import asyncio

    from core.artifact_review_capture import reconcile_startup_reviews

    db, _page_id, review = _review_holding_page(review_env, monkeypatch)
    assert asyncio.run(reconcile_startup_reviews()) == [review["id"]]
    (row,) = events(db, "document.side_run.ended")
    assert (row[1]["how"], row[1]["started_by"]) == ("interrupted", "agent")


def test_withdrawn_review_fork_records_withdrawn(review_env, monkeypatch):
    from doceditor import review_requests

    db, _page_id, review = _review_holding_page(review_env, monkeypatch)
    actor = review_requests.ReviewActor("agent", "requester", "requester", "owner-token", "Requester")
    review_requests.cancel(db, review["id"], actor)
    (row,) = events(db, "document.side_run.ended")
    assert (row[1]["how"], row[1]["started_by"]) == ("withdrawn", "agent")


def test_received_reads_comments_and_project_once_per_call(db):
    from doceditor.health_records import received

    artifact, root, page, _fork = side_run_page(db)
    ids = [root["id"]] + [add_comment(db, artifact, author_id="owner", author="Owner",
                                      parent_id=root["id"])[0]["id"] for _ in range(4)]
    statements = []
    db.set_trace_callback(statements.append)
    try:
        with write_transaction(db, scope="test_health_batched") as connection:
            received(connection, "other-task", "owner", [{"id": i, "kind": "comment"} for i in ids])
    finally:
        db.set_trace_callback(None)
    assert sum("FROM doc_comments" in s for s in statements) == 1
    assert sum("FROM threads" in s for s in statements) == 1
    assert len([a for _, a in events(db, "document.comment.received") if a["task_id"] == "other-task"]) == 5


def test_bad_claim_timestamp_leaves_minutes_absent(db):
    _artifact, _root, page, fork_id = side_run_page(db)
    db.execute("UPDATE doc_page_claims SET claimed_at='t' WHERE node_id=?", (page,))
    db.commit()
    with write_transaction(db, scope="test_health_bad_time") as connection:
        page_claims.release_side_run(connection, fork_id, note=None, writes=0)
    (row,) = events(db, "document.side_run.ended")
    assert "minutes_claimed" not in row[1]
    assert row[1]["how"] == "clean"


def test_restart_records_interrupted_once(db):
    import asyncio

    from core.comment_side_run_runtime import reconcile_startup_side_runs

    _artifact, _root, _page, fork_id = side_run_page(db)
    assert asyncio.run(reconcile_startup_side_runs()) == [fork_id]
    assert asyncio.run(reconcile_startup_side_runs()) == []
    rows = events(db, "document.side_run.ended")
    assert len(rows) == 1
    assert rows[0][1]["how"] == "interrupted"


def test_no_copy_records_not_started(db):
    import asyncio

    from core.comment_side_run_runtime import failed
    from core.fork_last_send import NoColdStart

    _artifact, _root, _page, fork_id = side_run_page(db)
    asyncio.run(failed(fork_id, NoColdStart("nothing_sent")))
    (row,) = events(db, "document.side_run.ended")
    assert row[1]["how"] == "not_started"


def test_adapter_failure_after_launch_records_failed_once(db, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from core import comment_side_run_runtime as runtime, fork_last_send, fork_runtime

    _artifact, _root, _page, fork_id = side_run_page(db)
    request = SimpleNamespace(cold_source=None)

    async def copy_request(_request, _kind):
        return SimpleNamespace()

    async def fail_adapter(*_args, **_kwargs):
        raise RuntimeError("adapter failed before first call")

    monkeypatch.setattr(fork_last_send, "fork_request", copy_request)
    monkeypatch.setattr(fork_runtime, "invoke_fork", fail_adapter)

    async def run():
        try:
            await runtime._invoke(fork_id, request, asyncio.Event())
        except RuntimeError as error:
            await runtime.failed(fork_id, error)
            await runtime.failed(fork_id, error)

    asyncio.run(run())
    rows = events(db, "document.side_run.ended")
    assert len(rows) == 1
    assert rows[0][1]["how"] == "failed"


def test_bad_comment_time_does_not_stop_delivery(db):
    from datetime import datetime, timezone

    seed_thread(db, "owner")
    artifact = seed_document(db, "owner")
    comment, feedback = add_comment(db, artifact, author_kind="user", author_id=None)
    db.execute("UPDATE doc_comments SET created_at='bad' WHERE id=?", (comment["id"],))
    db.commit()
    before = datetime.now(timezone.utc)
    deliver_person_comment(db, feedback["batch_ids"], artifact)
    after = datetime.now(timezone.utc)
    rows = [(ts, attrs) for ts, attrs in events(db, "document.comment.received")
            if attrs["comment_id"] == comment["id"]]
    assert len(rows) == 1
    assert before <= datetime.fromisoformat(rows[0][0]) <= after
    assert db.execute("SELECT state FROM doc_feedback_batches WHERE id=?", (feedback["batch_ids"][0],)).fetchone()[0] == "delivered"


def test_bad_comment_time_does_not_stop_reply_or_answer_event(db):
    artifact, root, page, _fork = side_run_page(db)
    db.execute("UPDATE doc_comments SET created_at='bad' WHERE id=? OR parent_id=?", (root["id"], root["id"]))
    db.commit()
    add_comment(db, artifact, author_id="owner", author="Owner", parent_id=root["id"])
    remaining = db.execute("SELECT COUNT(*) FROM doc_feedback_batch_items i JOIN doc_feedback_batches b ON b.id=i.batch_id "
                           "WHERE b.delivered_node_id=? AND i.answered_at IS NULL", (page,)).fetchone()[0]
    assert remaining == 0
    answers = [attrs for _, attrs in events(db, "document.comment.answered") if attrs["task_id"] == page]
    assert answers
    assert all("minutes_waited" not in attrs and "within_hour" not in attrs for attrs in answers)


def test_waiting_comment_is_received_once_before_any_run_takes_it(db):
    artifact, root, page, _fork_id = side_run_page(db)
    reply = person_reply(db, artifact, root["id"])
    delivery = db.execute(
        "SELECT b.given_run,b.given_message_id,i.answered_at FROM doc_feedback_batches b "
        "JOIN doc_feedback_batch_items i ON i.batch_id=b.id WHERE i.comment_id=?", (reply["id"],),
    ).fetchone()
    assert tuple(delivery) == (None, None, None)
    received = [(ts, attrs) for ts, attrs in events(db, "document.comment.received")
                if attrs["comment_id"] == reply["id"] and attrs["task_id"] == page]
    assert len(received) == 1
    created = db.execute("SELECT created_at FROM doc_comments WHERE id=?", (reply["id"],)).fetchone()[0]
    from datetime import datetime

    assert datetime.fromisoformat(received[0][0]) == datetime.fromisoformat(created)
    from doceditor.health_records import received as record_received

    with write_transaction(db, scope="test_health_received_retry") as connection:
        record_received(connection, page, "owner", [{"id": reply["id"], "kind": "comment"}])
    assert len([attrs for _, attrs in events(db, "document.comment.received")
                if attrs["comment_id"] == reply["id"] and attrs["task_id"] == page]) == 1
    assert not any(attrs["comment_id"] == reply["id"] for _, attrs in events(db, "document.comment.answered"))


def test_received_on_landing_and_answered_per_flipped_item(db):
    _artifact, root, page, _fork = side_run_page(db)
    rows = events(db, "document.comment.received")
    assert any(attrs["task_id"] == page and attrs["comment_id"] == root["id"] for _, attrs in rows)
    pending = db.execute("SELECT i.comment_id FROM doc_feedback_batch_items i JOIN doc_feedback_batches b "
                         "ON b.id=i.batch_id WHERE b.delivered_node_id=? AND i.answered_at IS NULL", (page,)).fetchall()
    before = len(events(db, "document.comment.answered"))
    with write_transaction(db, scope="test_health_answer") as connection:
        count = feedback_answered.mark_thread(connection, root["id"], "owner")
        assert count == len(pending)
        assert feedback_answered.mark_thread(connection, root["id"], "owner") == 0
    answers = events(db, "document.comment.answered")[before:]
    assert len(answers) == count
    for _, attrs in answers:
        assert attrs["task_id"] == page
        assert attrs["minutes_waited"] >= 0
        assert attrs["within_hour"] in {"true", "false"}
        assert not ({"text", "name", "path", "answered_by"} & attrs.keys())
