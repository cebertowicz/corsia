"""The note for a comment side run whose launch was refused after its start note: it couldn't start, who is still
waiting, and that the agent will hear when to take the page or that another run has it. Each way the page goes from
there does tell it, but for a task closed meanwhile, where nobody waits any more."""

from __future__ import annotations

import uuid

import pytest

from doc_feedback_helpers import add_comment, seed_thread
from doceditor import (
    feedback_answered,
    feedback_batches,
    page_breaks,
    page_claims,
    side_run_not_started,
    side_run_notes,
)
from doceditor.comment_state_updates import update_comment
from infra.database import write_transaction
from page_claim_helpers import side_run_page
from plan_execution_helpers import finish_turn, open_turn
from plans import public
from plans.boundary import PlanActor
from prompts import comment_side_run as text
from test_comment_side_run import _person_edit
from test_side_run_not_started import _turn_end, _work_on_the_page_task
from test_side_run_notes import _fail, _mutate, db, digest  # noqa: F401 - ``db`` and ``digest`` are fixtures

DIGEST = "[PASSIVE CONTEXT DIGEST]\n"
PERSON = PlanActor(None, "owner-token", None, kind="user")


@pytest.fixture
def run(db, digest):  # noqa: F811
    """A side run whose start note main has read, about to be refused at its launch."""
    artifact_id, root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_comment_note(fork_id)
    assert "is working on" in digest(db)[0]
    return artifact_id, root, page, fork_id


def _couldnt_start(db, artifact_id: str, who: str = "the user") -> str:  # noqa: F811
    return (f"A side run of yours on {public.artifact_name(db, artifact_id)} couldn't start, so it answered nothing: "
            f"{who} is still waiting, and the page's task is still open. Carry on with your own task. You'll be told "
            "when to take the page, or if another side run starts on it.")


def _wakes(db) -> dict[str, str]:  # noqa: F811
    return {str(row[0]): str(row[1]) for row in db.execute(
        "SELECT id, content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'")}


def _told_since(db, before: dict[str, str]) -> str:  # noqa: F811
    (told,) = [content for message_id, content in _wakes(db).items() if message_id not in before]
    return told


def _start_again(db, page: str) -> str:  # noqa: F811
    fork_id = str(uuid.uuid4())
    with write_transaction(db, scope="test_start_again") as connection:
        assert side_run_not_started.start_again(connection, "owner", page, "turn-1", fork_id)
    return fork_id


def _resolve(db, root) -> None:  # noqa: F811
    with write_transaction(db, scope="test_resolve") as connection:
        update_comment(connection, root["id"], {"resolved": True}, user_name="Sam")


# ---- What comes after the note ----

@pytest.mark.parametrize("kind", [page_breaks.START, page_breaks.RELEASE])
def test_main_on_other_work_is_told_at_its_break(db, digest, run, kind):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    assert digest(db)[0] == DIGEST + _couldnt_start(db, artifact_id)
    before = _wakes(db)
    page_breaks.on_break("owner", page, kind)
    assert "couldn't start. The page is yours now." in _told_since(db, before)


def test_main_on_other_work_is_told_at_its_next_clean_turn_end(db, digest, run):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    assert digest(db)[0] == DIGEST + _couldnt_start(db, artifact_id)
    before = _wakes(db)
    finish_turn(db, "turn-1")
    _turn_end("error")
    assert _wakes(db) == before and page_claims.holder(db, page)["holder"] == "blocked"  # a failed end says nothing
    open_turn(db, "owner", "turn-2")
    finish_turn(db, "turn-2")
    _turn_end()
    assert "couldn't start. The page is yours now." in _told_since(db, before)


@pytest.mark.parametrize("main", ["free", "related"])
def test_main_free_or_on_related_work_is_told_in_the_same_write(db, digest, run, main):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    if main == "free":
        finish_turn(db, "turn-1")
    else:
        _work_on_the_page_task(db, page)
    digest(db)
    before = _wakes(db)
    _fail(db, fork_id, no_copy=True)
    # The wake takes the note along as the input just before it, so main reads the two together.
    (note,) = db.execute("SELECT content FROM messages WHERE thread_id='owner' AND id LIKE 'context-digest:%' "
                         "ORDER BY seq DESC LIMIT 1").fetchone()
    assert note == DIGEST + _couldnt_start(db, artifact_id)
    assert "couldn't start. The page is yours now." in _told_since(db, before)


def test_another_side_run_s_start_note_follows_it(db, digest, run):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    assert digest(db)[0] == DIGEST + _couldnt_start(db, artifact_id)
    side_run_notes.start_comment_note(_start_again(db, page))
    assert digest(db)[0] == DIGEST + text.SIDE_RUN_STARTED.format(
        page=public.artifact_name(db, artifact_id), who="the user", why="commented there")


@pytest.mark.parametrize("launched", [True, False], ids=["too_large_again", "no_copy_to_launch"])
def test_after_a_second_refusal_the_break_still_tells(db, digest, run, launched):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    assert digest(db)[0] == DIGEST + _couldnt_start(db, artifact_id)
    second = _start_again(db, page)
    if launched:
        side_run_notes.start_comment_note(second)
    _fail(db, second, no_copy=True)
    # A try with nothing to launch wrote no start note, so the first note still stands and nothing is added.
    assert digest(db)[0] == (DIGEST + _couldnt_start(db, artifact_id) if launched else None)
    before = _wakes(db)
    page_breaks.on_break("owner", page, page_breaks.RELEASE)
    assert "couldn't start. The page is yours now." in _told_since(db, before)


def test_once_every_comment_is_resolved_the_break_says_the_page_is_not_its(db, digest, run):  # noqa: F811
    _artifact, root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    _resolve(db, root)
    before = _wakes(db)
    page_breaks.on_break("owner", page, page_breaks.RELEASE)
    assert "couldn't start. The page isn't yours; carry on with your task." in _told_since(db, before)


def test_once_the_page_s_task_is_closed_no_word_comes_and_nothing_is_left_to_do(db, digest, run):  # noqa: F811
    _artifact, _root, page, fork_id = run
    _fail(db, fork_id, no_copy=True)
    _mutate(db, page, "close_node", PERSON, reason="Not needed")
    before = _wakes(db)
    page_breaks.on_break("owner", page, page_breaks.RELEASE)
    assert _wakes(db) == before and page_claims.holder(db, page) is None


# ---- Who is still waiting ----

def _an_agent_comments(db, artifact_id: str, page: str) -> None:  # noqa: F811
    """Another agent's comment, delivered to the page's task after the person's."""
    seed_thread(db, "author", title="Research")
    db.commit()
    _row, feedback = add_comment(db, artifact_id)
    (batch_id,) = feedback["batch_ids"]
    assert feedback_batches.close_batch(db, batch_id, "submit")[0]
    owed = feedback_answered.owed_batches(db, page)
    assert batch_id in owed and len(owed) > 1  # both the agent and the person wait


def test_with_several_waiting_it_names_the_one_waiting_longest(db, digest, run):  # noqa: F811
    artifact_id, _root, page, fork_id = run
    _an_agent_comments(db, artifact_id, page)
    _fail(db, fork_id, no_copy=True)
    assert _couldnt_start(db, artifact_id) in digest(db)[0]


def test_one_already_answered_is_not_named(db, digest, run):  # noqa: F811
    artifact_id, root, page, fork_id = run
    _an_agent_comments(db, artifact_id, page)
    _resolve(db, root)
    _fail(db, fork_id, no_copy=True)
    assert _couldnt_start(db, artifact_id, who="Research") in digest(db)[0]


def test_a_person_whose_edit_alone_waits_is_named(db, digest, run):  # noqa: F811
    artifact_id, root, page, first = run
    _fail(db, first, no_copy=True)
    _person_edit(db, artifact_id)
    _resolve(db, root)
    second = _start_again(db, page)
    side_run_notes.start_comment_note(second)
    _fail(db, second, no_copy=True)
    assert _couldnt_start(db, artifact_id) in digest(db)[0]


@pytest.mark.parametrize("gone", ["resolved", "closed"])
def test_with_nobody_waiting_it_only_says_the_run_ended(db, digest, run, gone):  # noqa: F811
    artifact_id, root, page, fork_id = run
    if gone == "resolved":
        _resolve(db, root)
    else:
        _mutate(db, page, "close_node", PERSON, reason="Not needed")
    digest(db)
    _fail(db, fork_id, no_copy=True)
    told = digest(db)[0]
    assert text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id)) in told
    assert "still waiting" not in told
