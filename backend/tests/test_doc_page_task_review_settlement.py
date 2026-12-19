"""A review on the page's one task ends alone; whichever input finishes last accepts the task.

The page's one task is done only when everything in it is answered. A review
joins the reviewer's page task, so its submit or cancel must not
close the comments that task also holds, and their settlement must not end the
review early.

A review reaches the page task two ways, and every case runs on both: routed there at once when
the reviewer's main run is free, or escalated from the review fork that held the page while
the reviewer was on unrelated work.
"""

import threading

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, batches, feedback_nodes, seed_document
from doceditor import feedback_batches, review_requests as reviews
from doceditor.comment_state_updates import update_comment
from infra.database import get_db, write_transaction
from plans import public
from plans.review_request_framing import OPEN_INPUT_DELIVERY_NOTE, STOPPED_DELIVERY_NOTE, WITHDRAWN_WHILE_OPEN_NOTE
from plan_execution_helpers import agent_watch, armed_watch, open_turn
from test_doc_review_requests import request as fork_request, review_env, stored  # noqa: F401

OPEN_NOTE_TAIL = OPEN_INPUT_DELIVERY_NOTE.format(evidence="").strip()
WITHDRAWN_TAIL = WITHDRAWN_WHILE_OPEN_NOTE.format(requester="", time="").split(").", 1)[1].strip()
STOPPED_TAIL = STOPPED_DELIVERY_NOTE.format(evidence="").strip()
REQUESTER = reviews.ReviewActor("agent", "requester", "requester", "owner-token", "Requester")


@pytest.fixture(params=["routed", "escalated"])
def route(request):
    return request.param


def _shared_page_task(db, aid, route):
    """The reviewer's page task holding another agent's reply, then the review joined into it by ``route``."""
    if route == "escalated":
        # The reviewer works a task for another document, so the review runs in its own fork.
        add_person_comment(db, seed_document(db, "reviewer", name="Other.md"))
    root, _ = add_comment(db, aid, author_id="reviewer", author="Reviewer")
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    reply, _ = add_comment(db, aid, author_id="second", author="Second", parent_id=root["id"])
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    page = feedback_nodes(db, "reviewer")[-1]
    if route == "escalated":
        # No run has the page now (main took it for the reply while free; it has since let go).
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page["id"],))
        db.commit()
        open_turn(db, "reviewer")
        row = fork_request(db, aid)
        assert row["state"] == "forked"
        row = reviews.escalate_fork(db, row["id"])
    else:
        row = fork_request(db, aid)
        assert row["reason"] == "page_task"
    assert (row["state"], row["node_id"]) == ("handed_back", page["id"])
    return page["id"], row["id"], reply["id"]


def _answer_reply(db, comment_id):
    with write_transaction(db, scope="test_resolve_reply") as connection:
        update_comment(connection, comment_id, {"resolved": True}, actor_thread_id="reviewer")


def _submit_review(db, aid):
    add_comment(db, aid, author_id="reviewer", author="Reviewer", submit=True)


def _accepts(db, node_id):
    return db.execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND new_state='accepted'", (node_id,),
    ).fetchone()[0]


def test_review_submitted_first_leaves_the_task_open_and_the_last_comment_accepts_it(review_env, route):
    db, aid = review_env
    node_id, request_id, reply_id = _shared_page_task(db, aid, route)

    _submit_review(db, aid)

    assert stored(db, request_id)["state"] == "submitted"
    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    assert node.description.count(OPEN_NOTE_TAIL) == 1

    _answer_reply(db, reply_id)

    assert public.get_node(node_id, db=db).state == "accepted"
    assert _accepts(db, node_id) == 1


def test_comments_answered_first_leave_the_task_for_the_review_to_accept(review_env, route):
    db, aid = review_env
    node_id, request_id, reply_id = _shared_page_task(db, aid, route)
    before = public.get_node(node_id, db=db).description

    _answer_reply(db, reply_id)

    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    assert node.description == before  # a settlement that finds a review open adds no note
    assert stored(db, request_id)["state"] == "handed_back"

    _submit_review(db, aid)

    assert stored(db, request_id)["state"] == "submitted"
    assert public.get_node(node_id, db=db).state == "accepted"
    assert _accepts(db, node_id) == 1


def test_the_requester_gets_the_verdict_while_comments_stay_open(review_env, route):
    db, aid = review_env
    node_id, request_id, _reply_id = _shared_page_task(db, aid, route)

    _submit_review(db, aid)

    view = reviews.get_request(db, request_id)
    assert view["state"] == "submitted"
    assert reviews.review_state(db, stored(db, request_id)) == "ended"
    assert public.get_node(node_id, db=db).state not in {"accepted", "closed"}


def test_cancel_with_comments_open_ends_only_the_review(review_env, route):
    db, aid = review_env
    node_id, request_id, _reply_id = _shared_page_task(db, aid, route)

    before = public.get_node(node_id, db=db).description
    row = stored(db, request_id)

    reviews.cancel(db, request_id, REQUESTER)
    reviews.cancel(db, request_id, REQUESTER)
    public.note_review_withdrawn(db, node_id, {**row, "requester_display": "Requester"})

    assert stored(db, request_id)["state"] == "withdrawn"
    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    # Only appended: the review's framing and everything else stay as they were.
    assert node.description.startswith(before)
    assert node.description.count(WITHDRAWN_TAIL) == 1
    assert WITHDRAWN_WHILE_OPEN_NOTE.format(requester="Requester", time=row["created_at"]) in node.description


def test_cancel_with_nothing_else_open_closes_the_task_as_before(review_env, route):
    db, aid = review_env
    node_id, request_id, reply_id = _shared_page_task(db, aid, route)
    _answer_reply(db, reply_id)

    reviews.cancel(db, request_id, REQUESTER)

    assert stored(db, request_id)["state"] == "withdrawn"
    node = public.get_node(node_id, db=db)
    assert node.state == "closed"
    assert WITHDRAWN_TAIL not in node.description


def test_review_and_last_comment_finishing_together_accept_the_task_once(review_env, route):
    db, aid = review_env
    node_id, request_id, reply_id = _shared_page_task(db, aid, route)
    start = threading.Barrier(2)
    errors: list[BaseException] = []

    def run(finish):
        connection = get_db()
        try:
            start.wait()
            finish(connection)
        except BaseException as exc:  # surfaced below
            errors.append(exc)
        finally:
            connection.close()

    workers = [
        threading.Thread(target=run, args=(lambda c: _answer_reply(c, reply_id),)),
        threading.Thread(target=run, args=(lambda c: _submit_review(c, aid),)),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)

    assert errors == []
    assert stored(db, request_id)["state"] == "submitted"
    assert public.get_node(node_id, db=db).state == "accepted"
    assert _accepts(db, node_id) == 1


def test_the_same_evidence_twice_adds_one_open_note(review_env, route):
    db, aid = review_env
    node_id, _request_id, _reply_id = _shared_page_task(db, aid, route)

    for _ in range(2):
        public.settle_review_node(
            db, node_id, evidence="Delivered in batch b1.", provenance="document.review_request", others_open=True,
        )

    node = public.get_node(node_id, db=db)
    assert node.description.count(OPEN_INPUT_DELIVERY_NOTE.format(evidence="Delivered in batch b1.")) == 1
    assert node.state not in {"accepted", "closed"}


def test_an_armed_watch_gets_the_stopped_note_and_leaves_the_watch_open(review_env, route):
    """The watch is its owner's to end, so the delivery notes it and commits: the review still
    reaches the owner, the task stays open, and the same evidence again adds nothing."""
    db, aid = review_env
    node_id, request_id, _reply_id = _shared_page_task(db, aid, route)
    agent_watch(db, node_id)
    armed = dict(armed_watch(db, node_id))

    _submit_review(db, aid)

    assert stored(db, request_id)["state"] == "submitted"
    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    assert node.description.count(STOPPED_TAIL) == 1
    assert OPEN_NOTE_TAIL not in node.description

    public.settle_review_node(db, node_id, evidence="Delivered in batch b1.",
                              provenance="document.review_request")
    public.settle_review_node(db, node_id, evidence="Delivered in batch b1.",
                              provenance="document.review_request")

    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    assert node.description.count(STOPPED_DELIVERY_NOTE.format(evidence="Delivered in batch b1.")) == 1
    assert dict(armed_watch(db, node_id)) == armed


def test_a_stopped_task_gets_the_stopped_note_never_the_open_one(review_env, route):
    db, aid = review_env
    node_id, request_id, _reply_id = _shared_page_task(db, aid, route)
    db.execute("UPDATE plans SET state='paused' WHERE id=?", (public.get_node(node_id, db=db).plan_id,))
    db.commit()

    _submit_review(db, aid)

    assert stored(db, request_id)["state"] == "submitted"
    node = public.get_node(node_id, db=db)
    assert node.state not in {"accepted", "closed"}
    assert node.description.count(STOPPED_TAIL) == 1
    assert OPEN_NOTE_TAIL not in node.description
