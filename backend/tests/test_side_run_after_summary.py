"""A comment side run refused because the agent's chat was too full for a copy starts once the chat has been summarized:
at the next settled step, once, with everything the page owes by then, and never cold. Whatever else happens first (a
break, related work, an answer, a stop, a restart), the page goes as it does today.

The claim, the breaks, the runtime and the start on the app loop are real. Only the copy and its launch are stood in for:
``harness.cases`` says what each start in turn finds. The harnesses' own hooks are in
``test_side_run_after_summary_hooks``."""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest

from core import side_run_after_summary as after_summary
from core.thread_lifecycle_plans import on_archived
from core.turn_core import TurnIdentity
from doceditor import page_breaks, page_claims
from infra import app_loop
from infra.background_tasks import background_tasks
from infra.database import write_transaction
from page_claim_helpers import person_reply
from plan_execution_helpers import finish_turn, open_turn
from plans import service
from plans.boundary import PlanActor, mutate
from test_side_run_not_started import (  # noqa: F401 - ``side_run`` is a fixture
    NO_COPY_CASES, _claim, _comment_ids, _owed, _turn_end, _wakes, _work_on_the_page_task, side_run,
)

start_for_real = page_claims.start_side_run  # taken before ``side_run`` replaces it
TURN = TurnIdentity("turn-1", 1)
FULL, FITS, NO_COPY_YET = "warm_fork_over_window", "fits", "boundary_not_found:user,opening_send_answered"
BLOCKED = ("blocked", None, "no_copy")


@pytest.fixture
def harness(monkeypatch):
    """What each start finds, in order: a copy too large, one that fits, or the name of a case with no copy."""
    from core import fork_last_send, fork_runtime
    from core.fork_types import WarmForkUnusable

    seen = SimpleNamespace(cases=[FULL], launched=[], refusing=[], during=None, error=None)

    async def last_send(thread_id, *, target, binary):
        case = seen.cases.pop(0)
        return SimpleNamespace(case=case) if case in (FULL, FITS) else case

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        assert request.warm_source is not None, "a side run started cold"
        if request.warm_source.case == FULL:
            if seen.refusing:
                seen.refusing.pop(0)()
            raise WarmForkUnusable("too large", reason=FULL)
        seen.launched.append(request)
        if seen.during is not None:
            await seen.during(request)
        if seen.error is not None:
            raise seen.error
        return SimpleNamespace(raw_body="done")

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    return seen


@pytest.fixture
def page(side_run, monkeypatch):  # noqa: F811
    """The page of a side run about to start with a chat too full to copy."""
    monkeypatch.setattr(page_claims, "start_side_run", start_for_real)
    after_summary._pages.clear()
    after_summary._summarized.clear()
    yield side_run
    after_summary._pages.clear()
    after_summary._summarized.clear()


async def _quiet() -> None:
    """Until every start and side run under way has ended, one handed to the loop but not begun included."""
    from core.fork_runtime import handles

    await asyncio.sleep(0)  # a start handed over off the loop becomes a tracked task on the loop's next pass
    while waiting := [*background_tasks, *(handle.task for handle in handles.values())]:
        await asyncio.gather(*waiting, return_exceptions=True)
        await asyncio.sleep(0)


def _run(page, *steps) -> None:
    """The refused start, then ``steps`` in order, each once everything before it has ended."""
    from core import comment_side_run_runtime as runtime

    async def run():
        app_loop.capture(asyncio.get_running_loop())
        try:
            await runtime.start(page.fork_id)
            await _quiet()
            assert _claim(page.db, page.page) == BLOCKED and page.harness.launched == []
            for step in steps:
                step()
                await _quiet()
        finally:
            app_loop.clear()

    asyncio.run(run())


def _summary(turn=TURN) -> None:
    after_summary.step_settled("owner", turn, summarized=True)


def _step(turn=TURN) -> None:
    after_summary.step_settled("owner", turn, summarized=False)


def _ends(caplog) -> list[dict[str, str]]:
    """Each side run's end line, as its fields."""
    lines = [record.getMessage() for record in caplog.records
             if record.getMessage().startswith("comment side run end ")]
    return [dict(field.split("=", 1) for field in line.split() if "=" in field) for line in lines]


# ---- The start ----

def test_the_side_run_starts_at_the_step_after_the_summary_with_everything_owed_by_then(page, harness, caplog):
    harness.cases += [FITS]
    held = []

    async def during(request):
        held.append((_claim(page.db, page.page), {run for _batch, run in _owed(page.db, page.page)}))

    harness.during = during

    def a_comment_lands():
        person_reply(page.db, page.artifact_id, page.root["id"])
        assert _claim(page.db, page.page) == BLOCKED

    def nothing_yet():
        assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED

    before = len(_owed(page.db, page.page))
    with caplog.at_level(logging.INFO, logger="core.comment_side_run_runtime"):
        _run(page, _step, nothing_yet, a_comment_lands, _summary, nothing_yet, _step)

    (request,) = harness.launched
    assert request.fork_id != page.fork_id
    assert held == [(("fork", request.fork_id, None), {request.fork_id})]  # every batch, the late one too
    assert len(_owed(page.db, page.page)) == before + 1
    assert all(comment_id in request.instruction for comment_id in _comment_ids(page.db, page.page))
    assert after_summary._pages == {}

    # The health measure: the refused run and the one that followed it join on the page.
    refused, started = _ends(caplog)
    assert (refused["fork_id"], refused["start"], refused["start_case"], refused["after"]) == (
        page.fork_id, "not_started", FULL, "-")
    assert (started["fork_id"], started["start"], started["outcome"], started["after"]) == (
        request.fork_id, "warm", "clean", FULL)
    assert refused["page"] == started["page"] == page.page


def test_two_steps_settling_together_start_one_side_run(page, harness):
    harness.cases += [FITS, FITS]

    def both():
        _step()
        _step()

    _run(page, _summary, both, _step)
    assert len(harness.launched) == 1 and harness.cases == [FITS]


def test_a_step_that_settles_while_the_side_run_works_starts_no_other(page, harness):
    harness.cases += [FITS, FITS]

    async def during(_request):
        _summary()
        _step()

    harness.during = during
    _run(page, _summary, _step, _step)
    assert len(harness.launched) == 1


def test_a_side_run_still_working_when_the_next_turn_steps_says_what_it_followed(page, harness, caplog):
    harness.cases += [FITS]
    later = TurnIdentity("turn-2", 2)

    async def during(_request):
        _summary(later)
        _step(later)

    harness.during = during
    with caplog.at_level(logging.INFO, logger="core.comment_side_run_runtime"):
        _run(page, _summary, _step)
    assert len(harness.launched) == 1 and after_summary._pages == {}
    assert [(end["outcome"], end["after"]) for end in _ends(caplog)][-1] == ("clean", FULL)


# ---- A summary while the refusal is under way ----

def test_a_summary_installed_while_the_copy_is_being_refused_counts(page, harness):
    harness.cases += [FITS]
    harness.refusing = [_summary]
    _run(page, _step)
    assert len(harness.launched) == 1


def test_a_summary_installed_while_a_later_try_is_being_refused_counts(page, harness):
    harness.cases += [FULL, FITS]
    harness.refusing = [lambda: None, _summary]
    _run(page, _summary, _step, _step)
    assert len(harness.launched) == 1 and harness.cases == []


def test_a_summary_from_before_the_run_started_does_not_count(page, harness, monkeypatch):
    harness.cases += [FITS]
    monkeypatch.setitem(after_summary._started, "another-run", 1.0)  # else the summary isn't remembered at all
    _summary()
    assert "owner" in after_summary._summarized
    _run(page, _step, _step)
    assert harness.launched == [] and harness.cases == [FITS]


# ---- Refused again ----

def test_a_try_made_before_the_file_caught_up_is_made_again_at_the_next_step(page, harness, caplog):
    harness.cases += [NO_COPY_YET, FITS]

    def still_blocked():
        assert _claim(page.db, page.page) == BLOCKED and harness.launched == []

    with caplog.at_level(logging.INFO, logger="core.comment_side_run_runtime"):
        _run(page, _summary, _step, still_blocked, _step)
    assert len(harness.launched) == 1
    assert [(end["start"], end["start_case"], end["after"]) for end in _ends(caplog)] == [
        ("not_started", FULL, "-"), ("not_started", NO_COPY_YET, FULL), ("warm", "-", FULL)]


def test_it_starts_at_the_first_step_the_file_has_caught_up_with(page, harness):
    harness.cases += [NO_COPY_YET, NO_COPY_YET, NO_COPY_YET, FITS, FITS]
    _run(page, _summary, _step, _step, _step, _step, _step)
    assert len(harness.launched) == 1 and harness.cases == [FITS]


@pytest.mark.parametrize("case", ["transcript_unreadable", "launch_files_missing", "warm_fork_home_mismatch"])
def test_a_try_refused_for_what_a_later_step_can_t_change_is_the_last(page, harness, case):
    harness.cases += [case, FITS]
    _run(page, _summary, _step, _step, _summary, _step)
    assert harness.launched == [] and harness.cases == [FITS]
    assert _claim(page.db, page.page) == BLOCKED
    _the_agent_takes_it_at_its_break(page)


def test_a_try_that_is_still_too_large_waits_for_another_summary(page, harness):
    harness.cases += [FULL, FITS]

    def waits():
        assert harness.launched == [] and harness.cases == [FITS]
        assert _claim(page.db, page.page) == BLOCKED

    _run(page, _summary, _step, _step, waits, _summary, waits, _step)
    assert len(harness.launched) == 1


@pytest.mark.parametrize("case", NO_COPY_CASES)
def test_any_other_reason_for_no_copy_keeps_waiting_for_the_break(page, harness, case):
    harness.cases[:] = [case, FITS]
    _run(page, _summary, _step, _step)
    assert harness.launched == [] and harness.cases == [FITS]
    _the_agent_takes_it_at_its_break(page)


def test_a_side_run_that_started_and_then_failed_is_not_tried_again(page, harness):
    harness.cases += [FITS, FITS]
    harness.error = RuntimeError("the provider failed")
    _run(page, _summary, _step, _summary, _step)
    assert len(harness.launched) == 1 and _claim(page.db, page.page) is None


# ---- Something else came first ----

def _the_agent_takes_it_at_its_break(page) -> None:
    page_breaks.on_break("owner", page.page, page_breaks.RELEASE)
    assert _claim(page.db, page.page) == ("main", None, None)
    assert {run for _batch, run in _owed(page.db, page.page)} == {"main"}
    assert any("couldn't start" in note for _id, note in _wakes(page.db))


def test_the_agent_taking_the_page_first_keeps_it(page, harness):
    harness.cases += [FITS]
    _run(page, lambda: _the_agent_takes_it_at_its_break(page), _summary, _step, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == ("main", None, None)


def _block_again(page) -> None:
    """The refused run's row as it was, so only the check under test can refuse the start."""
    with write_transaction(page.db, scope="test_block_again") as db:
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page.page,))
        db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,claimed_at,blocked_by) "
                   "VALUES (?,'owner','blocked','2026-12-26T00:00:00+00:00','no_copy')", (page.page,))


@pytest.mark.parametrize("row", ["as_the_break_left_it", "still_blocked"])
def test_an_agent_that_moved_to_related_work_is_left_to_it(page, harness, row):
    harness.cases += [FITS]

    def related():
        _work_on_the_page_task(page.db, page.page)
        if row == "still_blocked":
            _block_again(page)

    _run(page, _summary, related, _step, _step)
    # Leaving its other page for this one hands that page to a side run, as today; this page gets none.
    assert [request for request in harness.launched if page.page in request.instruction] == []
    assert _claim(page.db, page.page) == (BLOCKED if row == "still_blocked" else ("main", None, None))


def test_a_page_with_every_comment_resolved_starts_nothing(page, harness):
    harness.cases += [FITS]

    def resolve():
        from doceditor.comment_state_updates import update_comment

        with write_transaction(page.db, scope="test_resolve") as db:
            update_comment(db, page.root["id"], {"resolved": True}, user_name="Sam")

    _run(page, _summary, resolve, _step, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED


def test_a_page_whose_task_settled_starts_nothing(page, harness):
    harness.cases += [FITS]

    def settle():
        node = service._node_row(page.db, page.page)
        mutate(str(node["plan_id"]), "close_node",
               {"node_id": page.page, "expected_revision": node["revision"], "reason": "Not needed"},
               actor=PlanActor(None, "owner-token", None, kind="user"), provenance="test",
               mutation_id=uuid.uuid4().hex, db=page.db)
        assert page_breaks.settled(page.db, page.page)

    _run(page, _summary, settle, _step, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED


def test_an_archived_thread_starts_nothing(page, harness):
    harness.cases += [FITS]

    def archive():
        with write_transaction(page.db, scope="test_archive") as db:
            db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id='owner'")
            on_archived(db, "owner")

    _run(page, _summary, archive, _step, _step)
    assert harness.launched == [] and _claim(page.db, page.page) is None


@pytest.mark.parametrize("next_turn", [False, True])
def test_a_stopped_turn_starts_nothing_and_no_later_turn_does(page, harness, next_turn):
    harness.cases += [FITS]
    later = TurnIdentity("turn-2", 2)

    def stop():
        finish_turn(page.db, "turn-1")
        _turn_end("cancelled")
        if next_turn:
            open_turn(page.db, "owner", "turn-2")

    steps = [lambda: _summary(later), lambda: _step(later)] if next_turn else [_step]
    _run(page, _summary, stop, *steps, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED


def test_a_restart_forgets_the_page_and_the_break_answers(page, harness):
    harness.cases += [FITS]

    def restart():
        after_summary._pages.clear()
        after_summary._summarized.clear()

    _run(page, _summary, restart, _step, _summary, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED
    _the_agent_takes_it_at_its_break(page)


@pytest.mark.parametrize("state", ["handed_back", "forked"])
def test_a_review_waiting_or_running_on_the_page_is_left_to_the_break(page, harness, state):
    harness.cases += [FITS]

    def review():
        page.db.execute(
            "INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,reviewer_thread_id,client_ids,"
            "state,state_changed_at,reason,node_id,fork_id,created_at) "
            "VALUES ('review-1',?,'user','sam','owner','[]',?,'t',?,?,?,'t')",
            (page.artifact_id, state, "page_task" if state == "handed_back" else None, page.page, uuid.uuid4().hex))
        page.db.commit()

    _run(page, _summary, review, _step, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED


def test_another_thread_s_summary_and_steps_change_nothing(page, harness):
    harness.cases += [FITS]

    def elsewhere():
        after_summary.step_settled("other", TURN, summarized=True)
        after_summary.step_settled("other", TURN, summarized=False)

    _run(page, elsewhere, _step)
    assert harness.launched == [] and _claim(page.db, page.page) == BLOCKED
