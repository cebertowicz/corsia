"""A review asked of an agent with a task for the page is routed like anything else, and a review fork holds the
page's one claim while it runs.

The reviewer's page task is opened by the person replying to the reviewer's comment, the way any reply
does it. Each test then sets who has the page and where the reviewer's main run is.
"""

from __future__ import annotations

import pytest

from doc_feedback_helpers import add_comment, add_person_comment, batches, deliver_person_comment, feedback_nodes, seed_document
from doceditor import feedback_batches, page_breaks, page_claims, page_reviews, page_wakes, review_lifecycle
from doceditor import review_requests as reviews
from infra.database import write_transaction
from page_claim_helpers import person_reply
from plan_execution_helpers import open_turn
from plans import public
from prompts import comment_side_run as text
from test_doc_review_requests import fork_comment, request, review_env, stored  # noqa: F401 (fixture)

REVIEW_WAKES = "SELECT content FROM messages WHERE thread_id='reviewer' AND id LIKE 'plan-wake:page_input:%'"


@pytest.fixture
def runs(monkeypatch):
    """The runs a release or break started, by kind; none really starts."""
    started: dict[str, list[str]] = {"side": [], "review": []}
    monkeypatch.setattr(page_claims, "start_side_run", started["side"].append)
    monkeypatch.setattr(page_reviews, "start_review_run", started["review"].append)
    return started


def _busy(db) -> str:
    """The reviewer works a task for another document it owns; returns that task's id."""
    add_person_comment(db, seed_document(db, "reviewer", name="Other.md"))
    (busy,) = feedback_nodes(db, "reviewer")
    return str(busy["id"])


def _page(db, aid: str) -> tuple[str, dict]:
    """The reviewer's page task for the PRD, opened by the person's reply to its comment; no run has
    the page. Returns the task's id and the reviewer's root comment."""
    root, _ = add_comment(db, aid, author_id="reviewer", author="Reviewer")
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    person_reply(db, aid, root["id"])
    page = str(feedback_nodes(db, "reviewer")[-1]["id"])
    _claim(db, page, None)
    return page, root


def _claim(db, node_id: str, holder: str | None, fork_id: str | None = None) -> None:
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))
    if holder is not None:
        db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at,blocked_by) "
                   "VALUES (?,?,?,?,'t',?)", (node_id, "reviewer", holder, fork_id,
                                              "usage_limit" if holder == "blocked" else None))
    db.commit()


def _nodes(db) -> int:
    return db.execute("SELECT COUNT(*) FROM plan_nodes").fetchone()[0]


def _release(db, fork_id: str) -> str | None:
    with write_transaction(db, scope="test_review_release") as connection:
        return page_claims.release_side_run(connection, fork_id, note=None, writes=0)


def test_a_reviewer_whose_main_run_has_the_page_gets_no_fork_and_hears_the_review(review_env, runs):
    db, aid = review_env
    page, _root = _page(db, aid)
    _claim(db, page, page_claims.MAIN)
    count = _nodes(db)

    result = request(db, aid)

    assert (result["state"], result["reason"], result["node_id"], result["fork_id"]) == (
        "handed_back", page_reviews.PAGE_TASK, page, None)
    assert result["outcome"] == "open"
    assert _nodes(db) == count
    assert dict(page_claims.holder(db, page))["holder"] == page_claims.MAIN
    (wake,) = [row[0] for row in db.execute(REVIEW_WAKES)]
    task = public.get_node(page, db=db)
    assert wake.startswith(
        f"[CORSIA plan] New on {task.title} (revision {task.requirements_revision}) from Requester: "
        "weigh it against the page and what the page was written from as your next step, then carry on.\n\nA review of `")
    assert "Requester's note (context from Requester," in wake and "Check claims" in wake
    assert task.description.count("A review of `") == 1
    assert runs == {"side": [], "review": []}


def test_a_free_reviewer_takes_the_page_and_the_review_joins_its_task(review_env):
    db, aid = review_env
    page, _root = _page(db, aid)

    result = request(db, aid)

    assert (result["state"], result["reason"], result["node_id"], result["fork_id"]) == (
        "handed_back", page_reviews.PAGE_TASK, page, None)
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN


def test_a_reviewer_on_unrelated_work_reviews_in_its_own_fork_which_holds_the_page(review_env):
    db, aid = review_env
    _busy(db)
    page, _root = _page(db, aid)
    open_turn(db, "reviewer")

    result = request(db, aid)

    assert (result["state"], result["node_id"]) == ("forked", None)
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, result["fork_id"])


def test_a_review_with_no_page_task_forks_as_before(review_env):
    db, aid = review_env

    result = request(db, aid)

    row = stored(db, result["id"])
    assert {key: row[key] for key in ("state", "reason", "node_id", "requesting_node_id", "note", "requester_kind")} == {
        "state": "forked", "reason": None, "node_id": None, "requesting_node_id": None, "note": "Check claims",
        "requester_kind": "agent"}
    assert row["fork_id"]
    assert db.execute("SELECT COUNT(*) FROM doc_page_claims").fetchone()[0] == 0
    assert _nodes(db) == 0


def test_a_page_task_review_main_finishes_is_submitted_through_the_lifecycle(review_env):
    db, aid = review_env
    page, _root = _page(db, aid)
    result = request(db, aid)
    assert result["state"] == "handed_back"

    add_comment(db, aid, author_id="reviewer", author="Reviewer", submit=True)

    assert stored(db, result["id"])["state"] == "submitted"


def test_a_review_landing_while_a_side_run_has_the_page_waits_and_then_runs_as_a_review_fork(review_env, runs):
    db, aid = review_env
    _busy(db)
    page, _root = _page(db, aid)
    _claim(db, page, page_claims.FORK, "other-run")
    open_turn(db, "reviewer")
    count = _nodes(db)

    result = request(db, aid)

    assert (result["state"], result["reason"], result["node_id"]) == ("handed_back", page_reviews.PAGE_TASK, page)
    assert result["fork_id"]
    assert db.execute(REVIEW_WAKES).fetchall() == []
    assert _nodes(db) == count

    assert _release(db, "other-run") == page_claims.FORK

    assert runs == {"side": [], "review": [result["id"]]}
    assert stored(db, result["id"])["state"] == "forked"
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, result["fork_id"])

    # That fork failing keeps the review on the task it already joined: no second copy, no new task.
    reviews.escalate_fork(db, result["id"], reason="limit")
    assert stored(db, result["id"])["node_id"] == page
    assert public.get_node(page, db=db).description.count("A review of `") == 1
    assert _nodes(db) == count
    # A failed run starts no run by itself: a review fork that fails at its step
    # limit lets the page go with no re-read, though the person's reply is still open there.
    assert runs == {"side": [], "review": [result["id"]]}
    assert db.execute("SELECT COUNT(*) FROM doc_page_claims WHERE node_id=?", (page,)).fetchone()[0] == 0


def test_a_waiting_review_goes_to_a_free_main_run_at_the_release(review_env, runs):
    db, aid = review_env
    page, _root = _page(db, aid)
    _claim(db, page, page_claims.FORK, "other-run")
    result = request(db, aid)
    assert stored(db, result["id"])["fork_id"]

    assert _release(db, "other-run") == page_claims.MAIN

    assert stored(db, result["id"])["fork_id"] is None
    assert len(db.execute(REVIEW_WAKES).fetchall()) == 1
    assert runs == {"side": [], "review": []}


def test_a_review_waiting_on_a_blocked_page_goes_to_main_at_the_break(review_env, runs):
    # After a run stopped at a limit, the agent takes the page itself at its next break, even when
    # that break is for unrelated work: no review fork starts.
    db, aid = review_env
    busy = _busy(db)
    page, _root = _page(db, aid)
    _claim(db, page, page_claims.BLOCKED)
    result = request(db, aid)
    assert stored(db, result["id"])["state"] == "handed_back"
    open_turn(db, "reviewer")

    page_breaks.on_break("reviewer", busy, page_breaks.START)

    assert runs == {"side": [], "review": []}
    row = stored(db, result["id"])
    assert (row["state"], row["node_id"], row["fork_id"]) == ("handed_back", page, None)
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.MAIN, None)


def _given_to_main(db, aid) -> tuple[str, str, dict]:
    """A free reviewer's main run is given a review on its page task, then starts a turn on its task
    for another document. Returns that task, the page task and the request."""
    busy = _busy(db)
    page, _root = _page(db, aid)
    result = request(db, aid)
    assert (result["state"], result["reason"], result["fork_id"]) == ("handed_back", page_reviews.PAGE_TASK, None)
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    open_turn(db, "reviewer")
    return busy, page, result


def test_a_review_main_has_not_submitted_waits_again_when_main_goes_to_unrelated_work(review_env, runs):
    db, aid = review_env
    busy, page, result = _given_to_main(db, aid)

    page_breaks.on_break("reviewer", busy, page_breaks.START)

    row = stored(db, result["id"])
    assert (row["state"], row["node_id"]) == ("forked", page)
    assert row["fork_id"]
    assert runs == {"side": [], "review": [result["id"]]}
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, row["fork_id"])


def test_a_review_main_submitted_stays_when_main_goes_to_unrelated_work(review_env, runs):
    db, aid = review_env
    busy, page, result = _given_to_main(db, aid)
    add_comment(db, aid, author_id="reviewer", author="Reviewer", submit=True)
    assert stored(db, result["id"])["state"] == "submitted"

    page_breaks.on_break("reviewer", busy, page_breaks.START)

    row = stored(db, result["id"])
    assert (row["state"], row["fork_id"]) == ("submitted", None)
    assert runs["review"] == []


def _review_given_to_free_main(db, aid, monkeypatch, kind: str = "agent") -> tuple[str, dict, dict, str, list]:
    """A free reviewer takes the page with the review, asked by ``kind``, and is woken with it; then a turn of
    main starts with its task for another document selected. Returns the page task, the reviewer's root comment,
    the request, the review's wake and the calls to ``give_back``."""
    _busy(db)
    page, root = _page(db, aid)
    result = request(db, aid, kind=kind)
    assert (result["state"], result["fork_id"]) == ("handed_back", None)
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    (wake,) = [str(row[0]) for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='reviewer' AND id LIKE 'plan-wake:%:document.review_request:%'")]
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (wake,)).fetchone()[0] == "queued"
    open_turn(db, "reviewer")
    assert page_claims.main_state(db, "reviewer", page) == page_claims.UNRELATED
    given_back: list = []
    give_back = page_reviews.give_back

    def counted(*args):
        given_back.append(args)
        return give_back(*args)

    monkeypatch.setattr(page_reviews, "give_back", counted)
    return page, root, result, wake, given_back


@pytest.mark.parametrize(("kind", "wake_kind"), [("agent", "page_input"), ("user", "intent_input")])
def test_a_comment_landing_while_main_s_turn_runs_the_review_stays_with_main_and_forks_no_second_review(
        review_env, runs, monkeypatch, kind, wake_kind):
    """Main's running turn took the review's wake: main is on the page whatever its selection says, so the
    review is not given back, no review fork starts, and the comment goes to main. A review the person asked
    for wakes main in the person's own wake kind, and counts the same."""
    db, aid = review_env
    page, root, result, wake, given_back = _review_given_to_free_main(db, aid, monkeypatch, kind)
    assert wake.startswith(f"plan-wake:{wake_kind}:")
    db.execute("UPDATE messages SET active_turn_id='turn-1' WHERE id=?", (wake,))
    db.commit()

    reply = person_reply(db, aid, root["id"])

    assert given_back == [] and runs == {"side": [], "review": []}
    row = stored(db, result["id"])
    assert (row["state"], row["fork_id"]) == ("handed_back", None)
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.MAIN, None)
    message_id = db.execute(
        "SELECT b.given_message_id FROM doc_feedback_batches b JOIN doc_feedback_batch_items i ON i.batch_id=b.id "
        "WHERE i.comment_id=?", (reply["id"],)).fetchone()[0]
    assert message_id not in (None, wake)
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()[0] == "queued"


def test_a_comment_landing_before_main_takes_the_review_wake_hands_the_review_to_its_fork_once(
        review_env, runs, monkeypatch):
    """The review's wake is untaken: the page goes to the review's own fork, and main's review wake is cancelled
    in the same write with its row kept, so the review is asked of one run only."""
    db, aid = review_env
    page, root, result, wake, given_back = _review_given_to_free_main(db, aid, monkeypatch)

    person_reply(db, aid, root["id"])

    assert len(given_back) == 1 and runs == {"side": [], "review": [result["id"]]}
    row = stored(db, result["id"])
    assert row["state"] == "forked" and row["fork_id"]
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, row["fork_id"])
    assert tuple(db.execute("SELECT delivery_state, active_turn_id FROM messages WHERE id=?", (wake,)).fetchone()) == (
        "cancelled", None)


def test_a_comment_landing_before_main_takes_the_review_s_re_wake_cancels_that_re_wake(
        review_env, runs, monkeypatch):
    """The review's first wake was cancelled and main was woken again with it, untaken yet: the page goes to the
    review's own fork, and that re-wake is cancelled in the same write with its row kept."""
    from infra.queued_input_settlement import cancel_queued

    db, aid = review_env
    page, root, result, wake, given_back = _review_given_to_free_main(db, aid, monkeypatch)
    revision = db.execute("SELECT delivery_revision FROM messages WHERE id=?", (wake,)).fetchone()[0]
    cancel_queued(db, "reviewer", wake, int(revision), error="stale_plan_wake")
    rewake = page_reviews.wake_main(db, page, stored(db, result["id"]))
    db.commit()
    assert rewake is not None and rewake.startswith(f"{wake}-after-")
    assert db.execute("SELECT delivery_state FROM messages WHERE id=?", (rewake,)).fetchone()[0] == "queued"

    person_reply(db, aid, root["id"])

    assert len(given_back) == 1 and runs == {"side": [], "review": [result["id"]]}
    assert stored(db, result["id"])["state"] == "forked"
    states = dict(db.execute("SELECT id, delivery_state FROM messages WHERE id IN (?,?)", (wake, rewake)).fetchall())
    assert states == {wake: "cancelled", rewake: "cancelled"}


def test_a_review_routed_to_the_page_task_is_no_handed_back_outcome(review_env, monkeypatch):
    from infra import product_events

    db, aid = review_env
    page, _root = _page(db, aid)
    events: list[tuple] = []
    monkeypatch.setattr(product_events, "emit_product_event", lambda *args, **kwargs: events.append(args))

    result = request(db, aid)

    assert (result["state"], result["reason"], result["node_id"]) == ("handed_back", page_reviews.PAGE_TASK, page)
    assert [args for args in events if args[0] == "documents" and args[1].startswith("review_")] == []


def _fork_holding_new_page(db, aid) -> tuple[dict, str]:
    """A review fork runs while the reviewer is on unrelated work and had no task for the page; the
    person replies to the fork's comment, which opens the page task. Returns the request and the task."""
    _busy(db)
    open_turn(db, "reviewer")
    result = request(db, aid)
    fork_comment(db, aid, result["id"])
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    root = db.execute("SELECT id FROM doc_comments WHERE author_thread_id='reviewer' ORDER BY created_at DESC").fetchone()
    person_reply(db, aid, root["id"])
    return result, str(feedback_nodes(db, "reviewer")[-1]["id"])


def test_a_comment_during_a_review_fork_starts_no_second_run_and_is_read_at_its_release(review_env, runs):
    db, aid = review_env
    result, page = _fork_holding_new_page(db, aid)

    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, result["fork_id"])
    assert runs["side"] == []

    with write_transaction(db, scope="test_review_fork_end") as connection:
        review_lifecycle.submit_without_batch(connection, aid, "reviewer", fork_end=True)

    assert stored(db, result["id"])["state"] == "submitted"
    assert len(runs["side"]) == 1
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, runs["side"][0])


def test_a_review_fork_stopping_at_an_account_limit_leaves_the_page_blocked(review_env, runs):
    db, aid = review_env
    result, page = _fork_holding_new_page(db, aid)

    reviews.escalate_fork(db, result["id"], reason=page_reviews.USAGE_LIMIT)

    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.BLOCKED, None)
    assert runs["side"] == []


def test_a_withdrawn_review_fork_lets_go_with_no_last_read_and_whats_open_is_routed_again(review_env, runs):
    db, aid = review_env
    result, page = _fork_holding_new_page(db, aid)
    actor = reviews.ReviewActor("agent", "requester", "requester", "owner-token", "Requester")

    reviews.cancel(db, result["id"], actor)

    # The person's reply waiting on the page is not read by the withdrawn fork; it starts a comment
    # side run at this release, since the reviewer's main run is on unrelated work.
    assert stored(db, result["id"])["state"] == "withdrawn"
    assert (len(runs["side"]), runs["review"]) == (1, [])
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, runs["side"][0])


WAKES = "SELECT id, content FROM messages WHERE thread_id='reviewer' AND id LIKE 'plan-wake:%'"
CANCELLER = reviews.ReviewActor("agent", "requester", "requester", "owner-token", "Requester")


def _fork_holding_selected_page(db, aid, *, turn: bool) -> tuple[dict, str]:
    """A review fork runs while the reviewer had no task for the page; the person's reply to the fork's
    comment opens the page task, selected for the free reviewer, and the fork takes its page. With
    ``turn`` the reviewer's main run is in a turn on that task (related work); else it is free.
    Returns the request and the page task."""
    result = request(db, aid)
    fork_comment(db, aid, result["id"])
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    root = db.execute("SELECT id FROM doc_comments WHERE author_thread_id='reviewer' ORDER BY created_at DESC").fetchone()
    person_reply(db, aid, root["id"])
    page = str(feedback_nodes(db, "reviewer")[-1]["id"])
    if turn:
        open_turn(db, "reviewer")
    assert page_claims.main_state(db, "reviewer", page) == (page_claims.RELATED if turn else page_claims.FREE)
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.FORK, result["fork_id"])
    return result, page


def _side_run_news(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT text FROM doc_page_news WHERE thread_id='reviewer' AND node_id=? AND kind='side_run'", (page,))]


def _stopped_with_nothing_open(db, aid) -> str:
    """A free main's end for a withdrawn fork lists nothing open: the wake it opens carries it."""
    return f"A side run of yours on {public.artifact_name(db, aid)} stopped before it finished. What it wrote stays."


def _cancel(db, request_id: str) -> list[tuple[str, str]]:
    """Cancel the review; returns the wakes the reviewer got from it."""
    before = {row[0] for row in db.execute(WAKES)}
    reviews.cancel(db, request_id, CANCELLER)
    return [(str(row[0]), str(row[1])) for row in db.execute(WAKES) if row[0] not in before]


@pytest.mark.parametrize("turn", [False, True], ids=["free", "related"])
def test_a_withdrawn_review_fork_wakes_main_once_with_what_landed_while_it_held_the_page(review_env, runs, turn):
    """A cancel is not a failure: main free or on related work takes the page and hears what landed."""
    db, aid = review_env
    result, page = _fork_holding_selected_page(db, aid, turn=turn)
    (landed,) = [str(row[0]) for row in db.execute(
        "SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?", (page,))]

    wakes = _cancel(db, result["id"])

    assert stored(db, result["id"])["state"] == "withdrawn"
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == (page_claims.MAIN, None)
    ((wake_id, content),) = [(wake, content) for wake, content in wakes if "Please check this point." in content]
    given = db.execute("SELECT given_run, given_message_id FROM doc_feedback_batches WHERE id=?", (landed,)).fetchone()
    assert tuple(given) == (None, wake_id)
    # Main on related work also hears the run end in its progress note, which leaves the open items to that wake.
    progress = [content for wake, content in wakes if wake.startswith("plan-wake:side_run_progress:")]
    assert progress == ([f"{text.PROGRESS_FIRST.format(doc=public.artifact_name(db, aid))}\n{text.PROGRESS_STOPPED}"]
                        if turn else [])
    # A free main hears the end at the top of that wake instead of in a row, and it lists nothing open either.
    assert _side_run_news(db, page) == []
    if not turn:
        assert content.startswith(f"{_stopped_with_nothing_open(db, aid)}\n\n")
    assert runs == {"side": [], "review": []}


def test_a_withdrawn_review_fork_wakes_a_free_main_with_an_edit_only_batch_that_landed(review_env, runs):
    """Delivery has moved the edit into the task's description; main's one wake still names it."""
    from pathlib import Path

    from doceditor import feedback_batch_edits

    db, aid = review_env
    result, page = _fork_holding_selected_page(db, aid, turn=False)
    # The reply that opened the task is answered, so the edit is all that landed.
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
               "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
    db.commit()
    with write_transaction(db, scope="test_review_edit") as connection:
        edit = feedback_batch_edits.record_edit(
            connection, artifact_id=aid, recipient_id="reviewer", author_kind="user",
            author_id=feedback_batches.USER_AUTHOR_ID, actor_display="Sam",
            path=Path("/workspace/shared/PRD.md"), before=b"old\n", after=b"new\n",
        )
    deliver_person_comment(db, [edit], aid)
    row = db.execute("SELECT delivered_node_id, given_run FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()
    assert tuple(row) == (page, None)
    assert db.execute("SELECT COUNT(*) FROM doc_feedback_batch_items WHERE batch_id=?", (edit,)).fetchone()[0] == 0

    ((wake_id, content),) = _cancel(db, result["id"])

    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    doc = public.artifact_name(db, aid)
    assert f"Edit by the user on {doc}, already applied; its diff is in this task's description." in content
    assert "Please check this point." not in content
    assert db.execute("SELECT given_message_id FROM doc_feedback_batches WHERE id=?", (edit,)).fetchone()[0] == wake_id
    assert content.startswith(f"{_stopped_with_nothing_open(db, aid)}\n\n")
    assert _side_run_news(db, page) == []


@pytest.mark.parametrize("dead", ["cancelled", "failed"])
def test_a_batch_whose_only_wake_is_dead_is_given_to_main_on_related_work_when_a_review_fork_lets_go(
        review_env, runs, dead):
    """A wake's identity is its batches, so re-routing a batch whose wake was cancelled or failed finds that
    dead wake again: main, taking the page on related work, is woken again in a live wake named by the dead
    one and given the batch there, or its finish would stay refused for an item 'in a message for your next
    turn' that no turn will take."""
    db, aid = review_env
    result, page = _fork_holding_selected_page(db, aid, turn=True)
    (landed,) = [str(row[0]) for row in db.execute(
        "SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?", (page,))]
    with write_transaction(db, scope="test_review_dead_wake") as connection:
        wake = page_wakes.wake_main(connection, page, page_wakes.owed(connection, page))
        connection.execute("UPDATE messages SET delivery_state=? WHERE id=?", (dead, wake))
    assert wake is not None
    given = db.execute("SELECT given_run, given_message_id FROM doc_feedback_batches WHERE id=?", (landed,)).fetchone()
    assert tuple(given) == (None, wake)

    with write_transaction(db, scope="test_review_dead_wake_end") as connection:
        review_lifecycle.submit_without_batch(connection, aid, "reviewer", fork_end=True)

    assert stored(db, result["id"])["state"] == "submitted"
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    run, message_id = db.execute("SELECT given_run, given_message_id FROM doc_feedback_batches WHERE id=?",
                                 (landed,)).fetchone()
    state = db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()
    assert message_id != wake and state is not None and state[0] == "queued", (run, message_id, state)
    assert run != "main"
    assert runs == {"side": [], "review": []}


@pytest.mark.parametrize("dead", ["cancelled", "failed"])
def test_a_review_whose_wake_is_dead_reaches_main_in_a_live_wake_that_carries_it(review_env, runs, dead):
    """A review wake's identity is the request, so waking main with that review again finds the dead wake:
    it is written again, named by the dead one, and carries the review; asking again returns that re-wake."""
    db, aid = review_env
    page, _root = _page(db, aid)
    _claim(db, page, page_claims.MAIN)
    result = request(db, aid)
    (wake,) = [str(row[0]) for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='reviewer' AND id LIKE 'plan-wake:page_input:%'")]
    db.execute("UPDATE messages SET delivery_state=? WHERE id=?", (dead, wake))
    db.commit()
    row = stored(db, result["id"])

    with write_transaction(db, scope="test_review_rewake") as connection:
        again = page_reviews.wake_main(connection, page, row)

    assert again not in (None, wake)
    thread, state, content = db.execute("SELECT thread_id, delivery_state, content FROM messages WHERE id=?",
                                        (again,)).fetchone()
    assert (thread, state) == ("reviewer", "queued")
    assert "A review of `" in content
    with write_transaction(db, scope="test_review_rewake_again") as connection:
        assert page_reviews.wake_main(connection, page, row) == again
    assert runs == {"side": [], "review": []}


def test_a_review_fork_failing_into_the_page_s_task_wakes_a_free_reviewer_with_the_review(review_env, runs):
    """The escalated review joins the page task the reviewer already has: a free reviewer takes the page and
    hears the review now, in the one wake the fork's end sends."""
    db, aid = review_env
    result, page = _fork_holding_selected_page(db, aid, turn=False)
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
               "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
    db.commit()
    before = {row[0] for row in db.execute(WAKES)}

    reviews.escalate_fork(db, result["id"], reason="limit")

    assert stored(db, result["id"])["node_id"] == page
    assert page_claims.holder(db, page)["holder"] == page_claims.MAIN
    # One wake: the run's end, then the review as the task now holds it; no row for a break.
    (content,) = [str(row[1]) for row in db.execute(WAKES) if row[0] not in before]
    assert content.startswith(f"{_stopped_with_nothing_open(db, aid)}\n\n[CORSIA plan] New on ")
    assert "A review of `" in content
    assert _side_run_news(db, page) == []
    assert runs == {"side": [], "review": []}


def test_an_account_usage_limit_names_the_review_failure():
    from core.artifact_review_capture import failure_reason
    from core.fork_failures import ForkUsageLimit

    assert failure_reason(ForkUsageLimit("usage limit")) == page_reviews.USAGE_LIMIT
