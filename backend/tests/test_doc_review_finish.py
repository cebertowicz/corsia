"""Page rule 3: a reviewer's comments reach the owner at once; the review finishes only when the reviewer does."""

from datetime import datetime, timedelta, timezone

from doc_feedback_helpers import add_comment, batches
from doceditor import feedback_batches, review_lifecycle
from infra.database import write_transaction
from plans import public
from test_doc_review_node_compatibility import request
from test_doc_review_requests import fork_comment, request as fork_request, review_env, stored  # noqa: F401
from plan_execution_helpers import finish_turn, open_turn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _turn_end(db, thread_id="reviewer"):
    with write_transaction(db, scope="test_reviewer_turn_end") as connection:
        return feedback_batches.close_for_turn_end(connection, thread_id)


def _accepted_events(db, node_id):
    return db.execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND new_state='accepted'", (node_id,),
    ).fetchone()[0]


def test_an_agent_comment_is_delivered_by_the_sweep_without_the_clock_moving(review_env):
    db, aid = review_env
    add_comment(db, aid, author_id="reviewer")

    feedback_batches.close_due(_now(), db=db)

    assert [row["state"] for row in batches(db)] == ["delivered"]


def test_a_continuation_of_three_comments_submits_once_at_turn_end_and_counts_all_three(review_env):
    db, aid = review_env
    result = request(db, aid)
    for _ in range(3):
        add_comment(db, aid, author_id="reviewer")
        feedback_batches.close_due(_now(), db=db)

    # Each comment went to the owner as it was written, and none of them finished the review.
    assert [row["state"] for row in batches(db)] == ["delivered"] * 3
    assert stored(db, result["id"])["state"] == "handed_back"

    _turn_end(db)

    row = stored(db, result["id"])
    assert row["state"] == "submitted"
    assert review_lifecycle.request_comment_count(db, row) == 3
    assert public.get_node(result["node_id"], db=db).state == "accepted"
    assert _accepted_events(db, result["node_id"]) == 1
    _turn_end(db)
    assert _accepted_events(db, result["node_id"]) == 1


def test_a_pause_longer_than_the_old_quiet_window_does_not_submit(review_env):
    db, aid = review_env
    result = request(db, aid)
    add_comment(db, aid, author_id="reviewer")

    later = (datetime.now(timezone.utc) + timedelta(seconds=600)).isoformat()
    feedback_batches.close_due(later, db=db)

    assert [row["state"] for row in batches(db)] == ["delivered"]
    assert stored(db, result["id"])["state"] == "handed_back"
    assert public.review_is_open(db, result["node_id"])


def test_a_turn_end_submits_the_continuation_with_its_open_comment(review_env):
    db, aid = review_env
    result = request(db, aid)
    add_comment(db, aid, author_id="reviewer")

    _turn_end(db)

    [batch] = batches(db)
    assert (batch["state"], batch["closed_reason"]) == ("delivered", "turn_end")
    assert stored(db, result["id"])["state"] == "submitted"
    assert public.get_node(result["node_id"], db=db).state == "accepted"


def test_submit_true_still_finishes_the_continuation_at_once(review_env):
    db, aid = review_env
    result = request(db, aid)
    add_comment(db, aid, author_id="reviewer")
    feedback_batches.close_due(_now(), db=db)
    assert stored(db, result["id"])["state"] == "handed_back"

    add_comment(db, aid, author_id="reviewer", submit=True)

    assert stored(db, result["id"])["state"] == "submitted"
    assert review_lifecycle.request_comment_count(db, stored(db, result["id"])) == 2


def test_a_turn_end_with_no_continuation_comment_does_not_submit(review_env):
    db, aid = review_env
    result = request(db, aid)

    _turn_end(db)

    assert stored(db, result["id"])["state"] == "handed_back"


def test_the_fork_path_is_unchanged(review_env):
    """A fork's comments still go at once and its review ends only at the fork's own submit."""
    db, aid = review_env
    result = fork_request(db, aid)
    fork_comment(db, aid, result["id"])
    feedback_batches.close_due(_now(), db=db)
    assert stored(db, result["id"])["state"] == "forked"

    _turn_end(db)
    assert stored(db, result["id"])["state"] == "forked"

    from doceditor import review_feedback

    with write_transaction(db, scope="test_fork_submit"):
        review_feedback.submit_fork_feedback(db, result["id"], "reviewer", aid)
    assert stored(db, result["id"])["state"] == "submitted"


def _owner_available(db, available: bool) -> None:
    if available:
        db.execute("UPDATE threads SET lifecycle_state='active' WHERE id='owner'")
    else:
        db.execute("UPDATE threads SET lifecycle_state='archived',archived_reason='user' WHERE id='owner'")
    db.commit()


def test_a_turn_end_submits_against_the_delivered_batch_whatever_else_is_undelivered(review_env):
    """Mixed case: dev submits on the first delivered batch; the turn end does the same, only later."""
    db, aid = review_env
    result = request(db, aid)
    add_comment(db, aid, author_id="reviewer")
    feedback_batches.close_due(_now(), db=db)
    _owner_available(db, False)
    add_comment(db, aid, author_id="reviewer")
    feedback_batches.close_due(_now(), db=db)
    assert sorted(row["state"] for row in batches(db)) == ["delivered", "undelivered"]

    _turn_end(db)

    assert stored(db, result["id"])["state"] == "submitted"


def test_an_api_retry_with_no_reviewer_turn_running_finishes_the_review(review_env):
    """Every comment failed before the turn ended, so the turn end submitted nothing; the retry does."""
    db, aid = review_env
    result = request(db, aid)
    _owner_available(db, False)
    add_comment(db, aid, author_id="reviewer")
    feedback_batches.close_due(_now(), db=db)
    _turn_end(db)
    assert stored(db, result["id"])["state"] == "handed_back"
    _owner_available(db, True)

    [batch] = batches(db)
    assert feedback_batches.retry_batch(db, batch["id"])[0]

    assert stored(db, result["id"])["state"] == "submitted"
    assert public.get_node(result["node_id"], db=db).state == "accepted"


def test_an_api_retry_during_a_running_reviewer_turn_leaves_the_finish_to_its_turn_end(review_env):
    db, aid = review_env
    result = request(db, aid)
    _owner_available(db, False)
    add_comment(db, aid, author_id="reviewer")
    feedback_batches.close_due(_now(), db=db)
    _owner_available(db, True)
    turn = open_turn(db, "reviewer")

    [batch] = batches(db)
    assert feedback_batches.retry_batch(db, batch["id"])[0]
    assert stored(db, result["id"])["state"] == "handed_back"

    finish_turn(db, turn.turn_id)
    _turn_end(db)
    assert stored(db, result["id"])["state"] == "submitted"
