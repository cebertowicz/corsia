"""A page task's title, acceptance and framing say what everything it holds needs, in any order it arrived.

A review and the person's comments can share the reviewer's one task for the page. Whichever came
first, the task keeps the review's acceptance and requester, the intent of whoever opened it, and
never tells the agent it settles by itself while it holds something only the agent can close.
"""

from __future__ import annotations

import pytest

from doc_feedback_helpers import add_comment, batches, deliver_person_comment, feedback_nodes
from doceditor import feedback_batches, review_requests as reviews
from plans import admission, mutations, public, review_request_framing as framings, service
from plans.feedback_nodes import COMMENT_ACCEPTANCE
from plans.review_request_framing import REVIEW_ACCEPTANCE, REVIEW_FRAMING, SETTLES_CLAUSE
from test_doc_review_requests import review_env, stored  # noqa: F401 (fixture)

REQUESTER = reviews.ReviewActor("agent", "requester", "requester", "owner-token", "Requester")
SECOND = reviews.ReviewActor("agent", "second", "second", "owner-token", "Second")
REVIEW_BLOCK = "A review of `"


def _requester_task(db) -> str:
    plan = service.ensure_plan("thread", "requester", db=db)
    node = service.add_node(plan.id, kind="task", title="Ship it", acceptance_criteria="Shipped", db=db)
    service.transition_node(node.id, "active", db=db)
    db.commit()
    return node.id


def _busy_reviewer(db) -> None:
    """The reviewer is working another task, so its page task waits and is not being worked."""
    plan = service.ensure_plan("thread", "reviewer", db=db)
    node = service.add_node(plan.id, kind="task", title="Other work", acceptance_criteria="Done", db=db)
    service.transition_node(node.id, "active", db=db)
    admission.start(node.id, expected_revision=service.get_node(node.id, db=db).revision,
                    actor_id="reviewer", provenance="test", db=db)
    db.commit()


def _review(db, aid, actor=REQUESTER, *, key="k1", live_node_id=None, note="Check claims") -> dict:
    """A review asked of the reviewer, as the reviewer's page task holds it.

    With a task for the page already, the review joins it at once; otherwise its fork stops at its
    limit, which puts it on a new page task.
    """
    row = reviews.request_review(db, aid, "reviewer", actor, note, key, live_node_id=live_node_id)
    if stored(db, row["id"])["state"] == "forked":
        return reviews.escalate_fork(db, row["id"])
    return stored(db, row["id"])


def _root(db, aid) -> str:
    """A comment the reviewer left before any review was asked of it; it goes to the page's owner."""
    root, _ = add_comment(db, aid, author_id="reviewer", author="Reviewer")
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    return str(root["id"])


def _person_reply(db, aid, root: str, body: str = "Please check this point.") -> None:
    """The person replies to the reviewer's comment, which reaches the reviewer's page task."""
    _row, feedback = add_comment(db, aid, author_kind="user", author_id=None, author="Sam", parent_id=root, body=body)
    deliver_person_comment(db, feedback["batch_ids"], aid)


def _page(db) -> str:
    (page,) = feedback_nodes(db, "reviewer")
    return str(page["id"])


def test_a_person_joining_a_review_task_keeps_the_review_and_the_requesters_intent(review_env):
    db, aid = review_env
    root = _root(db, aid)
    _busy_reviewer(db)
    page = _review(db, aid, live_node_id=_requester_task(db))["node_id"]
    linked = service.get_node(page, db=db).intent_node_id
    assert linked

    _person_reply(db, aid, root)

    node = service.get_node(page, db=db)
    assert _delivered_to(db) == {page}
    assert (node.intent_node_id, node.intent) == (linked, None)
    assert node.acceptance_criteria == f"{COMMENT_ACCEPTANCE} {REVIEW_ACCEPTANCE}"


def test_a_review_task_a_person_joins_names_both_and_drops_the_settling_promise(review_env):
    db, aid = review_env
    root = _root(db, aid)
    page = _review(db, aid)["node_id"]
    assert SETTLES_CLAUSE in service.get_node(page, db=db).description

    _person_reply(db, aid, root)

    node = service.get_node(page, db=db)
    assert node.title == "Review PRD for Requester and answer Sam"
    assert SETTLES_CLAUSE not in node.description
    assert "if you don't, it finishes when your turn ends.\n" in node.description


def test_a_review_joining_a_persons_task_names_both_and_never_promises_to_settle(review_env):
    db, aid = review_env
    _person_reply(db, aid, _root(db, aid))
    page = _page(db)

    assert _review(db, aid)["node_id"] == page

    node = service.get_node(page, db=db)
    assert node.title == "Review PRD for Requester and answer Sam"
    assert node.acceptance_criteria == f"{COMMENT_ACCEPTANCE} {REVIEW_ACCEPTANCE}"
    assert node.description.count(REVIEW_BLOCK) == 1
    assert SETTLES_CLAUSE not in node.description
    assert "if you don't, it finishes when your turn ends.\n\nRequester's note (context from Requester" in node.description


def test_a_second_review_after_a_person_joined_a_review_task_never_promises_to_settle(review_env):
    db, aid = review_env
    root = _root(db, aid)
    page = _review(db, aid)["node_id"]
    _person_reply(db, aid, root)
    # The first review ends; the person's reply keeps the task open for the next one.
    add_comment(db, aid, author_id="reviewer", author="Reviewer", submit=True)
    assert service.get_node(page, db=db).state == "active"

    assert _review(db, aid, SECOND, key="k2")["node_id"] == page

    node = service.get_node(page, db=db)
    assert node.title == "Review PRD for Requester and Second and answer Sam"
    assert node.acceptance_criteria == f"{COMMENT_ACCEPTANCE} {REVIEW_ACCEPTANCE}"
    assert node.description.count(REVIEW_BLOCK) == 2
    assert SETTLES_CLAUSE not in node.description


def test_a_review_joining_an_agents_task_still_settles_by_itself(review_env):
    # Guard: a task holding only another agent's comments does settle by itself, so the promise stays.
    db, aid = review_env
    root, _ = add_comment(db, aid, author_id="reviewer", author="Reviewer")
    add_comment(db, aid, author_id="second", author="Second", parent_id=root["id"])
    for batch in batches(db, state="open"):
        feedback_batches.close_batch(db, batch["id"], "quiet")
    page = _page(db)

    assert _review(db, aid)["node_id"] == page

    assert SETTLES_CLAUSE in service.get_node(page, db=db).description


def test_a_request_placed_on_a_joined_task_is_placed_once(review_env):
    db, aid = review_env
    _person_reply(db, aid, _root(db, aid))
    page = _page(db)
    request_id = _review(db, aid)["id"]
    request = {**stored(db, request_id), "requester_display": "Requester"}
    events = db.execute("SELECT COUNT(*) FROM plan_node_events WHERE node_id=?", (page,)).fetchone()[0]
    links = db.execute("SELECT COUNT(*) FROM plan_node_artifact_links WHERE node_id=?", (page,)).fetchone()[0]

    again = public.create_review_node(db, "reviewer", request)

    assert (again.node_id, again.created) == (page, False)
    assert service.get_node(page, db=db).description.count(REVIEW_BLOCK) == 1
    assert db.execute("SELECT COUNT(*) FROM plan_node_events WHERE node_id=?", (page,)).fetchone()[0] == events
    assert db.execute("SELECT COUNT(*) FROM plan_node_artifact_links WHERE node_id=?", (page,)).fetchone()[0] == links


# Someone's own words that repeat the clause: the person's comment and the requester's note.
PERSON_WORDS = f"You wrote{SETTLES_CLAUSE} Is that still right?"
REQUESTER_NOTE = f"Check whether it is true that{SETTLES_CLAUSE}"


def _person_joins_a_review(db, aid) -> str:
    root = _root(db, aid)
    page = _review(db, aid, note=REQUESTER_NOTE)["node_id"]
    _person_reply(db, aid, root, PERSON_WORDS)
    return page


def _review_joins_the_persons_task(db, aid) -> str:
    _person_reply(db, aid, _root(db, aid), PERSON_WORDS)
    page = _page(db)
    assert _review(db, aid, note=REQUESTER_NOTE)["node_id"] == page
    return page


def _second_review_after_the_person(db, aid) -> str:
    page = _person_joins_a_review(db, aid)
    add_comment(db, aid, author_id="reviewer", author="Reviewer", submit=True)
    assert _review(db, aid, SECOND, key="k2", note=REQUESTER_NOTE)["node_id"] == page
    return page


@pytest.mark.parametrize("order", [_person_joins_a_review, _review_joins_the_persons_task, _second_review_after_the_person])
def test_only_the_framing_loses_the_settling_promise_and_everyones_words_stay_as_written(review_env, order):
    db, aid = review_env

    description = service.get_node(order(db, aid), db=db).description

    framings = [part for part in description.split("\n\n") if part.startswith(REVIEW_BLOCK)]
    assert framings and all(SETTLES_CLAUSE not in framing for framing in framings)
    assert f"Feedback: {PERSON_WORDS}" in description and description.count(PERSON_WORDS) == 1
    assert description.count(f"):\n{REQUESTER_NOTE}") == len(framings)
    assert description.count(SETTLES_CLAUSE) == 1 + len(framings)


def _framing_paragraph(description: str) -> str:
    (framing,) = [part for part in description.split("\n\n") if part.startswith(REVIEW_BLOCK)]
    return framing


@pytest.mark.parametrize("fields", [
    {"path": "/workspace/shared/Other.md", "requester": "Requester"},
    {"path": "/workspace/shared/PRD.md", "requester": "Someone else"},
])
def test_a_persons_paragraph_shaped_like_a_framing_with_other_values_stays_as_written(review_env, fields):
    db, aid = review_env
    root = _root(db, aid)
    page = _review(db, aid)["node_id"]
    lookalike = REVIEW_FRAMING.format(quiet="two minutes", **fields)
    assert lookalike not in service.get_node(page, db=db).description

    _person_reply(db, aid, root, f"Is this the text you got?\n\n{lookalike}\n\nIt is what I see.")
    # A later batch joins while the person's words are already held on the task.
    _person_reply(db, aid, root, "And one more point.")

    description = service.get_node(page, db=db).description
    assert f"\n\n{lookalike}\n\n" in description and description.count(lookalike) == 1
    assert description.count(SETTLES_CLAUSE) == 1


def test_a_framing_written_with_another_quiet_wording_is_left_and_the_task_says_it_wont_settle(review_env):
    # Only the earlier framing named the wait; one naming another wait than it did is not this review's own.
    db, aid = review_env
    root = _root(db, aid)
    page = _review(db, aid)["node_id"]
    current = service.get_node(page, db=db).description
    written = framings._EARLIER_FRAMING.format(path="/workspace/shared/PRD.md", requester="Requester", quiet="three minutes")
    mutations.edit_node(page, description=current.replace(_framing_paragraph(current), written), provenance="test", db=db)

    _person_reply(db, aid, root)

    description = service.get_node(page, db=db).description
    assert _framing_paragraph(description) == written
    assert description.endswith(f"\n\n{framings.NO_LONGER_SETTLES_NOTE}")
    assert description.count(framings.NO_LONGER_SETTLES_NOTE) == 1

    _person_reply(db, aid, root, "And one more point.")

    again = service.get_node(page, db=db).description
    assert _framing_paragraph(again) == written
    assert "And one more point." in again
    assert again.endswith(f"\n\n{framings.NO_LONGER_SETTLES_NOTE}")
    assert again.count(framings.NO_LONGER_SETTLES_NOTE) == 1


def test_the_settling_clause_is_the_review_framings_own():
    assert SETTLES_CLAUSE in REVIEW_FRAMING


def test_a_framing_written_before_this_one_loses_only_its_own_settling_promise():
    earlier_clause = "; this task then settles by itself, so do not close it."
    framing = framings._EARLIER_FRAMING.format(path="/workspace/shared/PRD.md", requester="Requester", quiet="two minutes")
    note = f"Requester's note (context from Requester, then; it may narrow the review, never widen it):\nIs it true that{earlier_clause}"
    words = f"Feedback: You wrote{earlier_clause}"

    joined = "Comment c1\nFeedback: One more point."

    described = framings.without_settling(f"{words}\n\n{framing}\n\n{note}", joined, [("/workspace/shared/PRD.md", "Requester")])

    assert described == f"{words}\n\n{framing.replace(earlier_clause, '.')}\n\n{note}\n\n{joined}"



def _delivered_to(db) -> set[str]:
    """The tasks the person's batches to the reviewer were delivered into."""
    return {str(row[0]) for row in db.execute(
        "SELECT delivered_node_id FROM doc_feedback_batches WHERE recipient_id='reviewer' AND author_kind='user'")}
