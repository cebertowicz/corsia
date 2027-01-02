"""A comment side run that can't start as an exact copy of the agent's last send doesn't start, and never starts
cold. Main on unrelated work: the page is held blocked until the agent's next break, where it takes the page with
everything open. Main free: it takes the page and is woken once. A review fork in the same cases keeps its cold
start."""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import uuid
from types import SimpleNamespace

import pytest

from doceditor import page_breaks, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import person_reply, side_run_page
from plan_execution_helpers import finish_turn
from plans import admission, service
from plans.boundary import PlanActor, mutate
from test_checkpoint_provider_adapters import _target

OWNER = PlanActor("owner", "owner-token", None)
WAKES = "SELECT id, content FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' ORDER BY rowid"
NOT_STARTED = "couldn't start"
# Every case where no exact copy can be launched, as the copy step names it: nothing sent yet, Native after a
# restart (no send held in this process), another account's copy, and a copy that changed again after its retake.
NO_COPY_CASES = ["nothing_sent", "native_nothing_held", "warm_fork_home_mismatch", "warm_prefix_changed"]


@pytest.fixture
def harness(monkeypatch):
    """The copy step and the fork launch, recorded instead of run. ``case`` picks why no copy can launch."""
    from core import fork_last_send, fork_runtime
    from core.fork_types import WARM_PREFIX_CHANGED, WarmForkUnusable

    seen = SimpleNamespace(case="nothing_sent", invoked=[])

    async def last_send(thread_id, *, target, binary):
        if seen.case in ("warm_fork_home_mismatch", "warm_prefix_changed"):
            return SimpleNamespace(name="copy")
        return seen.case

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        seen.invoked.append(request)
        if request.warm_source is None:
            return SimpleNamespace(raw_body="done")  # a cold start: what must never happen for a side run
        if seen.case == "warm_fork_home_mismatch":
            raise WarmForkUnusable("another account's copy", reason=fork_last_send.ANOTHER_ACCOUNT)
        raise WarmForkUnusable("copy changed", reason=WARM_PREFIX_CHANGED)

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    return seen


@pytest.fixture
def side_run(isolated_db, monkeypatch, harness):
    """A side run's committed claim on a page while the owner works on unrelated work, ready to ``start``.

    A usable cold start is on offer, so a run that went cold would; a side run must never ask for it."""
    from core import comment_side_run_runtime as runtime

    async def bound(request):
        return request

    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: _target("claude-code"))
    monkeypatch.setattr("core.fork_render.fork_binary", lambda *_args, **_kwargs: "harness-binary")
    monkeypatch.setattr("subagents.harness_tool_bridge.build_tool_registry", lambda _working_dir: None)
    monkeypatch.setattr(runtime, "bind_usage", bound)
    monkeypatch.setattr("core.artifact_review_source.cold_source",
                        lambda *_args, **_kwargs: (SimpleNamespace(protected_blocks=()), ""))
    db = get_db()
    artifact_id, root, page, fork_id = side_run_page(db)
    started.clear()
    _BASELINE.clear()
    _BASELINE.update(row[0] for row in db.execute(WAKES))
    yield SimpleNamespace(db=db, artifact_id=artifact_id, root=root, page=page, fork_id=fork_id, started=started,
                          harness=harness)
    db.close()
    runtime._forget(fork_id)


def _start(fork_id: str) -> None:
    from core import comment_side_run_runtime as runtime
    from core.fork_runtime import handles

    async def run():
        await runtime.start(fork_id)
        if fork_id in handles:
            await handles[fork_id].task

    asyncio.run(run())


def _claim(db, page: str) -> tuple | None:
    """The page's claim as (holder, fork_id, blocked_by), or None when no run has the page."""
    row = db.execute("SELECT * FROM doc_page_claims WHERE node_id=?", (page,)).fetchone()
    if row is None:
        return None
    return row["holder"], row["fork_id"], row["blocked_by"] if "blocked_by" in row.keys() else "(no column)"


# The wakes setup wrote (the busy task's selection, the comments' own), left out of every count.
_BASELINE: set[str] = set()


def _wakes(db) -> list[tuple[str, str]]:
    """The plan wakes written since the side run's claim committed."""
    return [(str(row[0]), str(row[1])) for row in db.execute(WAKES) if row[0] not in _BASELINE]


def _news(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute("SELECT text FROM doc_page_news WHERE node_id=?", (page,))]


def _in_wake(db, page: str) -> set:
    """The wakes the page task's batches went out in; a wake gives them to main once a turn takes it."""
    return {row[0] for row in db.execute(
        "SELECT given_message_id FROM doc_feedback_batches WHERE delivered_node_id=?", (page,))}


def _owed(db, page: str) -> list[tuple[str, str | None]]:
    """Each batch delivered to the page task, oldest first, with the run it was given to."""
    return [(str(row[0]), row[1]) for row in db.execute(
        "SELECT id, given_run FROM doc_feedback_batches WHERE delivered_node_id=? ORDER BY created_at, id", (page,))]


def _comment_ids(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT i.comment_id FROM doc_feedback_batch_items i JOIN doc_feedback_batches b ON b.id=i.batch_id "
        "WHERE b.delivered_node_id=? AND i.comment_id IS NOT NULL", (page,))]


def _no_cold_launch(harness) -> None:
    assert all(request.warm_source is not None for request in harness.invoked), "a side run started cold"


def _work_on_the_page_task(db, page: str) -> None:
    """Main's running turn selects the page task itself: related work."""
    current = db.execute("SELECT node_id FROM plan_node_attempts WHERE executor_thread_id='owner' "
                         "AND released_at IS NULL").fetchone()
    if current is not None and str(current[0]) != page:
        with write_transaction(db, scope="test_not_started_release"):
            admission.release(str(current[0]), "test", db=db)
    node = service._node_row(db, page)
    mutate(str(node["plan_id"]), "reorder", {"node_id": page, "expected_revision": node["revision"], "order_key": 0},
           actor=OWNER, provenance="test.not_started", mutation_id=uuid.uuid4().hex, db=db)
    node = service._node_row(db, page)
    mutate(str(node["plan_id"]), "start", {"node_id": page, "expected_revision": node["revision"]},
           actor=OWNER, provenance="test.not_started", mutation_id=uuid.uuid4().hex, db=db)
    assert page_claims.main_state(db, "owner", page) == page_claims.RELATED


# --- (a) main on unrelated work: no start, the page waits blocked for the next break --------------------------


@pytest.mark.parametrize("kind", [page_breaks.START, page_breaks.RELEASE], ids=["switch", "finish_or_set_aside"])
def test_no_copy_with_main_on_unrelated_work_starts_nothing_and_main_takes_the_page_at_its_break(side_run, kind):
    db, page = side_run.db, side_run.page

    _start(side_run.fork_id)

    assert side_run.harness.invoked == []
    assert _claim(db, page) == ("blocked", None, "no_copy")
    assert _wakes(db) == [] and _news(db, page) == []

    page_breaks.on_break("owner", page, kind)

    assert _claim(db, page) == ("main", None, None)
    assert {run for _batch, run in _owed(db, page)} == {"main"}
    assert side_run.started == []
    ((_id, note),) = _wakes(db)
    assert f"A side run of yours on {_page_name(db, page)} {NOT_STARTED}. The page is yours now." in note
    assert "usage limit" not in note and "What it wrote stays" not in note
    for comment_id in _comment_ids(db, page):
        assert f"comment {comment_id} " in note


def _page_name(db, page: str) -> str:
    from doceditor.side_run_progress import page_name

    return page_name(db, page)


def _turn_end(outcome: str = "completed") -> None:
    from automation.plan_liveness_terminal import on_thread_turn_complete
    from automation.turn_end_effects import _record_turn_end

    _record_turn_end(on_thread_turn_complete, "owner", {"outcome": outcome})


def test_clean_turn_end_wakes_main_for_a_no_copy_block_without_a_plan_transition(side_run):
    db, page = side_run.db, side_run.page
    _start(side_run.fork_id)
    assert _claim(db, page) == ("blocked", None, "no_copy")
    finish_turn(db, "turn-1")
    _turn_end()
    assert _claim(db, page) == ("main", None, None)
    ((_id, note),) = _wakes(db)
    assert NOT_STARTED in note
    assert _comment_ids(db, page)
    for comment_id in _comment_ids(db, page):
        assert f"comment {comment_id} " in note
    assert _news(db, page) == []


def test_clean_turn_end_drives_the_idle_owner_after_queuing_the_page_wake(side_run, monkeypatch):
    from core.plan_turn_end import record_turn_end_logged
    from plans import public

    db, page = side_run.db, side_run.page
    _start(side_run.fork_id)
    finish_turn(db, "turn-1")
    driven = []

    async def drive(threads):
        driven.extend(threads)

    monkeypatch.setattr(public, "drive_threads", drive)
    asyncio.run(record_turn_end_logged("owner", "terminal write failed", "drive failed"))
    assert _claim(db, page) == ("main", None, None)
    assert len(_wakes(db)) == 1
    assert driven == ["owner"]


def test_failed_turn_end_leaves_a_no_copy_block_alone(side_run):
    db, page = side_run.db, side_run.page
    _start(side_run.fork_id)
    finish_turn(db, "turn-1")
    _turn_end("error")
    assert _claim(db, page) == ("blocked", None, "no_copy")
    assert _wakes(db) == [] and _news(db, page) == []


def test_clean_turn_end_leaves_a_usage_limit_block_alone(side_run):
    db, page = side_run.db, side_run.page
    with write_transaction(db, scope="test_turn_end_limit") as connection:
        page_claims.fail_side_run(connection, side_run.fork_id, at_limit=True)
    finish_turn(db, "turn-1")
    before = _wakes(db)
    _turn_end()
    assert _claim(db, page) == ("blocked", None, "usage_limit")
    assert _wakes(db) == before and _news(db, page) == []


# --- (b) a second comment on the blocked page tries no second start --------------------------------------------


def test_a_comment_on_a_page_blocked_for_no_copy_tries_no_second_start_and_both_wait_for_the_break(side_run):
    db, page = side_run.db, side_run.page
    _start(side_run.fork_id)
    before = len(_owed(db, page))

    person_reply(db, side_run.artifact_id, side_run.root["id"])

    assert side_run.started == [] and side_run.harness.invoked == []
    assert _claim(db, page) == ("blocked", None, "no_copy")
    assert _wakes(db) == []
    assert len(_owed(db, page)) == before + 1

    page_breaks.on_break("owner", page, page_breaks.RELEASE)

    assert {run for _batch, run in _owed(db, page)} == {"main"}
    ((_id, note),) = _wakes(db)
    for comment_id in _comment_ids(db, page):
        assert f"comment {comment_id} " in note


# --- (c) main free, or on related work, takes the page at once --------------------------------------------------


def test_no_copy_with_main_free_wakes_it_once_with_everything_owed_and_leaves_no_news(side_run):
    db, page = side_run.db, side_run.page
    finish_turn(db, "turn-1")

    _start(side_run.fork_id)

    assert side_run.harness.invoked == []
    assert _claim(db, page) == ("main", None, None)
    ((wake_id, content),) = _wakes(db)
    assert _news(db, page) == []
    assert f"A side run of yours on {_page_name(db, page)} {NOT_STARTED}. The page is yours now." in content
    assert _in_wake(db, page) == {wake_id}
    for comment_id in _comment_ids(db, page):
        assert f"comment {comment_id} " in content


def test_no_copy_with_main_on_related_work_hands_it_the_page(side_run):
    db, page = side_run.db, side_run.page
    _work_on_the_page_task(db, page)

    _start(side_run.fork_id)

    assert side_run.harness.invoked == []
    assert _claim(db, page) == ("main", None, None)
    # Each batch went to main, in a wake or by name.
    assert all(run == "main" or message is not None for run, message in db.execute(
        "SELECT given_run, given_message_id FROM doc_feedback_batches WHERE delivered_node_id=?", (page,)))


# --- (d) a comment landing on a page blocked for no copy reaches a main that is free or on related work ---------


def test_a_comment_on_a_page_blocked_for_no_copy_wakes_a_main_that_has_gone_idle(side_run):
    db, page = side_run.db, side_run.page
    _start(side_run.fork_id)
    assert _claim(db, page) == ("blocked", None, "no_copy")
    finish_turn(db, "turn-1")

    reply = person_reply(db, side_run.artifact_id, side_run.root["id"])

    assert _claim(db, page) == ("main", None, None)
    assert side_run.started == []
    ((wake_id, content),) = _wakes(db)
    assert f"comment {reply['id']} " in content and f"comment {side_run.root['id']} " in content
    assert _in_wake(db, page) == {wake_id}


def test_a_comment_on_a_page_blocked_for_no_copy_reaches_main_on_related_work(side_run):
    db, page = side_run.db, side_run.page
    """Every break unblocks the thread's pages and main's selection moves only at a break, so this state is set
    directly: the rule in ``route`` for a comment that lands while main is on related work."""
    _work_on_the_page_task(db, page)
    db.execute("UPDATE doc_page_claims SET holder='blocked', fork_id=NULL, blocked_by='no_copy' WHERE node_id=?",
               (page,))
    db.commit()
    side_run.started.clear()  # the other document's page went to a side run when main left its task

    reply = person_reply(db, side_run.artifact_id, side_run.root["id"])

    assert _claim(db, page) == ("main", None, None)
    assert side_run.started == []
    assert any(f"comment {reply['id']} " in content for _id, content in _wakes(db))


def test_a_comment_on_a_page_blocked_at_a_usage_limit_wakes_no_one_even_with_main_idle(side_run):
    """After a limit the agent's own task comes first; the page waits for that task's next break."""
    db, page = side_run.db, side_run.page
    with write_transaction(db, scope="test_not_started_limit") as connection:
        page_claims.fail_side_run(connection, side_run.fork_id, at_limit=True)
    finish_turn(db, "turn-1")
    before = _wakes(db)

    person_reply(db, side_run.artifact_id, side_run.root["id"])

    assert _claim(db, page) == ("blocked", None, "usage_limit")
    assert _wakes(db) == before and side_run.started == []


# --- (e) every no-copy case ends as (a) or (c), never as a cold start --------------------------------------------


@pytest.mark.parametrize("case", NO_COPY_CASES)
@pytest.mark.parametrize("main", ["unrelated", "free"])
def test_no_case_without_an_exact_copy_starts_a_side_run_cold(side_run, case, main):
    db, page = side_run.db, side_run.page
    side_run.harness.case = case
    if main == "free":
        finish_turn(db, "turn-1")

    _start(side_run.fork_id)

    _no_cold_launch(side_run.harness)
    if main == "unrelated":
        assert _claim(db, page) == ("blocked", None, "no_copy") and _wakes(db) == []
    else:
        assert _claim(db, page) == ("main", None, None) and len(_wakes(db)) == 1 and _news(db, page) == []


@dataclasses.dataclass(frozen=True)
class _Request:
    fork_id: str
    thread_id: str
    target: object
    binary: str | None
    cold_source: object
    warm_source: object = None
    reasoning_effort: str | None = None
    vendor_account_id: str | None = None


# --- (f) a review fork keeps its cold start in the same cases ------------------------------------------------------


@pytest.mark.parametrize("case", NO_COPY_CASES)
def test_a_review_fork_still_starts_cold_where_no_exact_copy_can_launch(harness, case):
    """The review fork passes a cold source and no cold retry of its own (``test_fork_last_send``); each of
    these cases still launches it cold."""
    from core import fork_last_send
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND

    harness.case = case
    request = _Request("review-1", "owner", _target("claude-code"), "harness-binary", SimpleNamespace())
    modes = []

    result = asyncio.run(fork_last_send.invoke(request, asyncio.Event(), ARTIFACT_REVIEW_KIND,
                                               started=lambda mode, case="": modes.append(mode)))

    assert result.raw_body == "done"
    assert harness.invoked[-1] is request and request.warm_source is None
    assert modes[-1] in ("cold", "cold_after_warm")


# --- the stored reason --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("holder", "fork_id", "blocked_by"), [
    ("blocked", None, None), ("main", None, "no_copy"), ("fork", "run-1", "usage_limit"),
    ("blocked", None, "something_else"),
])
def test_the_claim_table_refuses_a_blocked_row_without_a_reason_and_a_reason_anywhere_else(
        isolated_db, holder, fork_id, blocked_by):
    db = get_db()
    try:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.execute("INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at,blocked_by) "
                       "VALUES ('page','owner',?,?,'t',?)", (holder, fork_id, blocked_by))
    finally:
        db.close()


# --- the instruction names the tag refusal as the run will read it -------------------------------------------------


def test_the_instruction_quotes_the_tag_refusal_the_run_reads(monkeypatch):
    """The instruction tells the run how to recognise a refused tag; its words must be the real error's."""
    from doceditor import comment_recipients
    from prompts.comment_side_run import INSTRUCTION

    monkeypatch.setattr(comment_recipients, "taggable_agents", lambda *_args, **_kwargs: [])
    with pytest.raises(comment_recipients.TagValidationError) as refused:
        comment_recipients.validate_tags(None, user_id="user", thread_id="owner", agent_ids=["outside"])
    message = str(refused.value.args[-1]).lower()
    assert "tagged agents must be in the" in message and "visible roster" in message
    assert "If the tag is refused (the error says tagged agents must be in the visible roster)" in INSTRUCTION
    assert "tag_unavailable" not in INSTRUCTION
