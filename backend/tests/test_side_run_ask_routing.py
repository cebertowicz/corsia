"""A side run that asks another agent on the page: its tagging reply answers the comment, and the other
agent's later reply is routed like any comment, with no new routing for asks."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import add_comment, seed_thread
from doceditor import feedback_answered, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import side_run_page
from plan_execution_helpers import finish_turn, open_turn
from plans import public

WAKES = "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'"


@pytest.fixture
def db(isolated_db, monkeypatch):
    from doceditor import live_runtime

    # The side run's replies are durable writes, not a live editor's owner-loop path; a manager kept by
    # the session's integration app belongs to another loop.
    monkeypatch.setattr(live_runtime, "_manager", None)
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


def _helper(db) -> None:
    """Another agent in the owner's roster, so the owner may tag it."""
    seed_thread(db, "helper")
    db.execute("UPDATE threads SET agent_enabled=1, agent_status='active', agent_responsibility='Metrics' "
               "WHERE id='helper'")
    db.commit()


def _side_run_reply(fork_id: str, arguments: dict) -> dict:
    """A reply the side run writes through its own tool call, as the agent."""
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool
    from tools.documents import DocCommentCreateTool
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(DocCommentCreateTool())
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    result = asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, registry, asyncio.Event(),
                                           "doc_comment_create", arguments))
    assert result.startswith("{"), result
    return json.loads(result)["comment"]


def _helper_reply(db, artifact_id: str, root_id: str) -> dict:
    """The tagged agent's answer in the thread, delivered as its turn's end does."""
    row, _feedback = add_comment(db, artifact_id, author_id="helper", author="Metrics", parent_id=root_id,
                                 body="The figure counts finished tasks only.", submit=True)
    return row


def _asked(db) -> tuple[str, dict, str, str]:
    """A side run holds the page and has asked the helper in the thread, saying what it asked."""
    _helper(db)
    artifact_id, root, page, fork_id = side_run_page(db)
    reply = _side_run_reply(fork_id, {
        "parent_id": root["id"], "tagged_agent_ids": ["helper"],
        "body": "I asked Metrics what this figure counts; the page doesn't say. They'll answer here."})
    assert reply["tagged_agent_ids"] == ["helper"]
    return artifact_id, root, page, fork_id


def _release(db, fork_id: str) -> str | None:
    with write_transaction(db, scope="test_side_run_ask") as connection:
        return page_claims.release_side_run(connection, fork_id, note=None, writes=1, settle=True)


def _helper_batches(db) -> list[str]:
    return [str(row[0]) for row in db.execute("SELECT id FROM doc_feedback_batches WHERE recipient_id='helper'")]


def test_a_tagging_reply_answers_the_comment_and_a_clean_end_settles_the_page_task(db):
    """(a) The side run's reply marks the person's items answered; the helper is asked through its own batch;
    with nothing else owed, the clean end marks the page's task done and wakes no one."""
    _artifact, _root, page, fork_id = _asked(db)
    assert feedback_answered.owed_batches(db, page) == []
    assert _helper_batches(db)
    before = _wakes(db)

    _release(db, fork_id)

    assert public.get_node(page, db=db).state in public.TERMINAL_STATES
    assert _wakes(db) == before
    assert page_claims.holder(db, page) is None


@pytest.mark.parametrize("main", ["free", "unrelated"])
def test_the_helper_s_later_answer_opens_a_new_page_task_routed_like_any_comment(db, main):
    """(b) After the settle, the helper's answer is a batch to the agent, who is in the thread. It opens a new
    task for the page: main takes it when free; a new side run when main is on unrelated work."""
    artifact_id, root, page, fork_id = _asked(db)
    _release(db, fork_id)
    finish_turn(db, "turn-1")
    if main == "unrelated":
        open_turn(db, "owner", "turn-2")

    answer = _helper_reply(db, artifact_id, root["id"])

    (batch,) = db.execute(
        "SELECT b.id, b.delivered_node_id FROM doc_feedback_batches b JOIN doc_feedback_batch_items i "
        "ON i.batch_id=b.id WHERE i.comment_id=? AND b.recipient_id='owner'", (answer["id"],)).fetchall()
    new_page = str(batch["delivered_node_id"])
    assert new_page != page and public.get_node(new_page, db=db).state not in public.TERMINAL_STATES
    claim = page_claims.holder(db, new_page)
    if main == "free":
        assert claim["holder"] == page_claims.MAIN
    else:
        assert claim["holder"] == page_claims.FORK and db.started == [fork_id, claim["fork_id"]]


def test_an_answer_the_side_run_never_read_keeps_the_task_open_and_wakes_a_free_main_once(db):
    """(c) The helper answers while the run holds the page and the run ends without reading it: no settle,
    and a free main is woken once with what the task owes; the end adds no row. (The answer's own row, written
    when it landed while main was on unrelated work, is the landing's.)"""
    artifact_id, root, page, fork_id = _asked(db)
    _helper_reply(db, artifact_id, root["id"])
    assert feedback_answered.owed_batches(db, page)
    finish_turn(db, "turn-1")
    before, rows = _wakes(db), _news(db, page)

    assert _release(db, fork_id) == page_claims.MAIN

    assert public.get_node(page, db=db).state not in public.TERMINAL_STATES
    assert len(_wakes(db) - before) == 1
    assert _news(db, page) == rows


def test_an_answer_the_side_run_read_and_answered_settles_with_no_wake(db):
    """(d) The run reads the helper's answer and replies to the person with it: nothing is owed, so the clean
    end settles the task and wakes no one."""
    artifact_id, root, page, fork_id = _asked(db)
    _helper_reply(db, artifact_id, root["id"])
    _side_run_reply(fork_id, {"parent_id": root["id"],
                              "body": "Metrics says the figure counts finished tasks only; I added that to the page."})
    assert feedback_answered.owed_batches(db, page) == []
    finish_turn(db, "turn-1")
    before = _wakes(db)

    _release(db, fork_id)

    assert public.get_node(page, db=db).state in public.TERMINAL_STATES
    assert _wakes(db) == before
