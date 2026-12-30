"""The person's words on a page point at the task that holds the goal, in the reader's own plan.

A comment opens a page task beside the work the document belongs to; the reply that joins
it while it is being worked on is what wakes the agent. Each test goes through the comment
routes and reads the notice from the thread's own input queue.
"""

from __future__ import annotations

import json

import pytest

from infra.database import get_db
from plans import asked, service
from plans.feedback_items import load_feedback_items
from plans.feedback_wake import wake_page_holder
from tests.asked_helpers import DONE, GOAL, PUBLIC, RUN_GOAL, attach, piece, run, task
from tests.doc_feedback_helpers import (
    MODEL, add_comment, add_person_comment, deliver_person_comment, feedback_nodes, seed_document,
)
from tests.review_settle_helpers import AUTHOR, thread


@pytest.fixture
def db(isolated_db):
    """A database whose threads run a model comments can reach."""
    connection = get_db()
    connection.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-1','Project','t','t')")
    for name in (AUTHOR, "helper", "reviewer", "author"):
        thread(connection, name, spawned_by=None if name == AUTHOR else AUTHOR, model=MODEL)
    yield connection
    connection.close()


def owned_document(db, owner: str, node_id: str | None) -> str:
    """A document of ``owner``'s, registered for the task it was written in when there is one."""
    artifact_id = seed_document(db, owner)
    if node_id is not None:
        db.execute("UPDATE artifact_registrations SET origin_plan_node_id=? WHERE artifact_id=?", (node_id, artifact_id))
        db.commit()
    return artifact_id


def page_task(db, owner: str, artifact_id: str):
    """The page task the person's first comment opened, in hand, and that comment."""
    root, _ = add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, owner)
    return node, root


def reply(db, artifact_id: str, root) -> None:
    _row, feedback = add_comment(
        db, artifact_id, author_kind="user", author_id=None, author="Sam", parent_id=root["id"],
        body="Leave out the Saturday movers.",
    )
    deliver_person_comment(db, feedback["batch_ids"], artifact_id)
    db.commit()


def notice(db, owner: str, kind: str = "intent_input"):
    """The newest notice of its kind; a first comment sends one too when nothing else is in hand."""
    return db.execute(
        "SELECT * FROM messages WHERE thread_id=? AND id LIKE ? ORDER BY rowid DESC LIMIT 1",
        (owner, f"plan-wake:{kind}:%"),
    ).fetchone()


def new_line(node) -> str:
    return (
        f"[CORSIA plan] The person said something new about {node.title} (revision {node.requirements_revision}). "
        "Their words are in `intent_input`; the task's intent and acceptance criteria are in `asked`. If their words set "
        "anything the finished result must now meet or leave out (a condition, a limit, a decided change), add it to the "
        "acceptance criteria in your own words, or change the line it replaces, and keep every other line as it is "
        f"(edit node {node.id}). Do this even when the intent stays the same, and as well as changing the work: helpers "
        "and reviewers are given that list, not this comment. Change the intent only if what they want has changed. If "
        "they are asking, wondering or have not decided, leave the task as it is and carry on. "
    )


def shown(row) -> dict:
    """The one block a notice carries about what was asked."""
    assert row["content"].count('"asked"') == 1
    return json.loads(row["content"].splitlines()[-1])["asked"]


def old_line(node) -> str:
    return (
        f"[CORSIA plan] New words from the person may bear on {node.title} "
        f"(revision {node.requirements_revision}). "
        "If they change the task, revise its intent and add these words; if not, carry on. "
    )


def test_a_document_written_in_a_workflow_step_names_the_piece_and_not_the_step_or_the_run(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    artifact_id = owned_document(db, AUTHOR, steps["Estimate"])
    page, root = page_task(db, AUTHOR, artifact_id)

    reply(db, artifact_id, root)

    row = notice(db, AUTHOR)
    assert row["content"].startswith(new_line(whole))
    # The words still join the page task, and the wake stays current for as long as it is open.
    condition = json.loads(row["continuation_condition"])
    assert condition["subject_id"] == page["id"]
    assert condition["details"]["open_node_id"] == page["id"]
    assert json.loads(row["content"].splitlines()[-1])["intent_input"]["node_id"] == page["id"]
    # The task in hand is the page's own, outside the run; the list to change is the piece's, so it comes along.
    block = shown(row)
    assert (block["node_id"], block["intent"], block["acceptance_criteria"]) == (whole.id, GOAL, DONE)
    assert block["run_goal"]["intent"] == RUN_GOAL and "applies_to_your_work" in block


def test_a_list_too_long_to_carry_names_the_read(db):
    whole = piece(db, done="Every figure shows where it came from. " * 60)
    _phase, steps = run(db, parent=whole)
    artifact_id = owned_document(db, AUTHOR, steps["Estimate"])
    _page, root = page_task(db, AUTHOR, artifact_id)

    reply(db, artifact_id, root)

    block = shown(notice(db, AUTHOR))
    assert block["node_id"] == whole.id and "acceptance_criteria" not in block
    assert f"plan_read(node_id='{whole.id}')" in block["cut"]


def test_the_revision_named_is_the_pieces_own(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    artifact_id = owned_document(db, AUTHOR, steps["Estimate"])
    _page, root = page_task(db, AUTHOR, artifact_id)
    service.touch_node(db, whole.id, requirements_revision=4)
    db.commit()

    reply(db, artifact_id, root)

    assert notice(db, AUTHOR)["content"].startswith(new_line(service.get_node(whole.id, db=db)))


def test_a_document_no_task_owns_names_the_page_task(db):
    artifact_id = owned_document(db, AUTHOR, None)
    page, root = page_task(db, AUTHOR, artifact_id)

    reply(db, artifact_id, root)

    assert notice(db, AUTHOR)["content"].startswith(new_line(service.get_node(page["id"], db=db)))


def test_a_helper_is_named_a_task_it_can_edit_in_its_own_plan(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    attach(db, steps["Estimate"], "helper")
    own = task(db, owner="helper", title="Write the estimate")
    artifact_id = owned_document(db, "helper", own)
    _page, root = page_task(db, "helper", artifact_id)

    reply(db, artifact_id, root)

    row = notice(db, "helper")
    named = service.get_node(own, db=db)
    assert row["content"].startswith(new_line(named))
    # The block is the task the line says to edit, not the piece in the lead's plan, whose list it can't change.
    assert shown(row)["node_id"] == own and shown(row)["acceptance_criteria"] == named.acceptance_criteria
    assert whole.id not in row["content"]


def test_another_agents_items_keep_their_words(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    artifact_id = owned_document(db, AUTHOR, steps["Estimate"])
    page, root = page_task(db, AUTHOR, artifact_id)
    row, _ = add_comment(db, artifact_id, parent_id=root["id"])
    batch = db.execute(
        "SELECT b.* FROM doc_feedback_batches b JOIN doc_feedback_batch_items i ON i.batch_id=b.id "
        "WHERE i.comment_id=?", (row["id"],),
    ).fetchone()

    assert wake_page_holder(db, page["id"], [(batch, load_feedback_items(db, batch))]) is not None

    assert notice(db, AUTHOR, "page_input")["content"].startswith(
        f"[CORSIA plan] New on {page['title']} (revision {page['requirements_revision']}) from Author: "
        "weigh it against the page and what the page was written from as your next step, then carry on. ")


def test_a_public_reviewer_gets_the_words_as_they_were(db):
    whole = piece(db)
    _phase, steps = run(db, parent=whole, steps=PUBLIC)
    attach(db, steps["Review"], "reviewer")
    own = task(db, owner="reviewer", title="Write the findings")
    artifact_id = owned_document(db, "reviewer", own)
    page, root = page_task(db, "reviewer", artifact_id)

    reply(db, artifact_id, root)

    row = notice(db, "reviewer")
    assert row["content"].startswith(old_line(service.get_node(page["id"], db=db)))
    assert '"asked"' not in row["content"] and DONE not in row["content"] and whole.id not in row["content"]


def test_a_failed_lookup_sends_the_words_as_they_were(db, monkeypatch, caplog):
    whole = piece(db)
    _phase, steps = run(db, parent=whole)
    artifact_id = owned_document(db, AUTHOR, steps["Estimate"])
    page, root = page_task(db, AUTHOR, artifact_id)
    caplog.clear()

    def boom(*_args, **_kwargs):
        raise RuntimeError("the lookup failed")

    monkeypatch.setattr(asked, "own_piece", boom)
    reply(db, artifact_id, root)

    assert notice(db, AUTHOR)["content"].startswith(old_line(service.get_node(page["id"], db=db)))
    assert len([r for r in caplog.records if r.exc_info and "the lookup failed" in str(r.exc_info[1])]) == 1
    assert db.execute("SELECT COUNT(*) FROM doc_comments WHERE artifact_id=?", (artifact_id,)).fetchone()[0] == 2
