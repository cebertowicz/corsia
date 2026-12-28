"""The two passive notes a side run leaves its main run, the one rule that decides the end note, and the
wrap-up line a side run near its wall hears once. Sections 1 and 2 of the side-runs follow-up design:
both notes are journal notes read before the main run's next input and never a wake; the end note is
written only when this run's start note is in the journal and main didn't hear the end live, so a run
that never started leaves nothing and a restarted run is still ended; the wrap-up line rides the first
non-refused result at or after 25 minutes, once, on all three harnesses."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import page_claims, review_lifecycle, review_requests, side_run_notes
from infra.database import get_db, write_transaction
from infra.time import utc_now_iso
from page_claim_helpers import person_reply, side_run_page
from plan_execution_helpers import open_turn
from plans import public, service
from plans.boundary import PlanActor, mutate
from prompts import comment_side_run as text
from test_checkpoint_provider_adapters import _target

pytestmark = pytest.mark.usefixtures("signed_in_defaults")
OWNER = PlanActor("owner", "owner-token", None)


@pytest.fixture
def db(isolated_db, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", started.append)
    connection = get_db()
    yield connection
    connection.close()


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


@pytest.fixture
def digest(monkeypatch):
    """Materialize the pending digest with the clock suppressed: (content, metadata, message_id)."""
    from infra.passive_changes import materialize_pending_digest

    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)

    def materialize(connection, thread_id="owner"):
        accepted = materialize_pending_digest(connection, thread_id)
        # materialize leaves its cursor update uncommitted; commit it so the caller's next write on this
        # connection is its own, never a savepoint nobody commits.
        connection.commit()
        if accepted is None:
            return None, None, None
        row = connection.execute(
            "SELECT content,metadata FROM messages WHERE id=?", (accepted.message_id,)).fetchone()
        return row["content"], json.loads(row["metadata"]), accepted.message_id
    return materialize


def _release(db, fork_id: str, *, settle: bool = False, wrapped_up: bool = False) -> None:
    with write_transaction(db, scope="test_side_run_notes") as connection:
        page_claims.release_side_run(connection, fork_id, note=None, writes=1, settle=settle,
                                     wrapped_up=wrapped_up)


def _fail(db, fork_id: str, *, how: str = "failed", at_limit: bool = False, no_copy: bool = False,
          follow_ups=()) -> None:
    with write_transaction(db, scope="test_side_run_notes") as connection:
        page_claims.fail_side_run(connection, fork_id, at_limit=at_limit, no_copy=no_copy, how=how,
                                  follow_ups=follow_ups)


def _answer_all(db, page: str) -> None:
    db.execute("UPDATE doc_feedback_batch_items SET answered_at='t' WHERE batch_id IN "
               "(SELECT id FROM doc_feedback_batches WHERE delivered_node_id=?)", (page,))
    db.commit()


def _state(db, node_id: str) -> str:
    return public.get_node(node_id, db=db).state


def _news(db, page: str) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT text FROM doc_page_news WHERE node_id=? AND kind='side_run'", (page,))]


def _events(db, name: str):
    rows = db.execute("SELECT ts, attributes FROM outcome_events WHERE event_name=?", (name,)).fetchall()
    return [(row[0], json.loads(row[1])) for row in rows]


def _mutate(db, node_id: str, operation: str, actor: PlanActor, **params) -> dict:
    """A plan call as the agent's tools make it: in a write transaction, so its break runs after commit."""
    node = service._node_row(db, node_id)
    with write_transaction(db, scope="test_side_run_notes_plan") as connection:
        return mutate(str(node["plan_id"]), operation,
                      {"node_id": node_id, "expected_revision": node["revision"], **params}, actor=actor,
                      provenance="test.side_run_notes", mutation_id=uuid.uuid4().hex, db=connection).result


def _add_follow_up(db, page: str, title: str) -> str:
    created = _mutate(db, page, "add_follow_up", OWNER, title=title,
                      acceptance_criteria="What is left is done.", size="S")
    return str(created["follow_up"]["id"])


def _started_at(fork_id: str, elapsed: float) -> None:
    """The run started ``elapsed`` seconds ago, with no wrap-up heard yet."""
    from core import comment_side_run_runtime as runtime

    runtime._started[fork_id] = time.monotonic() - elapsed
    runtime._done.discard(fork_id)


def _run_executor(fork_id: str, *, result: str = "done", monkeypatch, authorize=None) -> str:
    """One tool call through the side run's executor, the one place all three harnesses reach."""
    from core import comment_side_run_runtime as runtime
    from core.comment_side_run_kind import execute_side_run_tool

    async def _no_record(_fork, _tool, _args):
        return None
    monkeypatch.setattr(runtime, "record_step", _no_record)
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", authorize or (lambda *a, **k: None))

    class Registry:
        async def execute(self, name, arguments):
            return result

    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    return asyncio.run(execute_side_run_tool(SimpleNamespace(tools=Registry()), "email_search",
                                             {"query": "x"}, asyncio.Event(), request))


# --- the two notes, read as main reads them ---------------------------------------------------------------


def test_the_start_note_is_read_before_the_next_input_and_carries_nothing_but_its_sentence(db, digest):
    from core import comment_side_run_runtime as runtime

    artifact_id, _root, page, fork_id = side_run_page(db)
    wakes = db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'").fetchone()[0]
    digest(db)  # flush whatever else the fixture journaled (the plan's owed status) so the note stands alone
    side_run_notes.start_comment_note(fork_id)  # the launch point's own write
    content, metadata, message_id = digest(db)
    sentence = text.SIDE_RUN_STARTED.format(
        page=public.artifact_name(db, artifact_id), who=side_run_notes.batch_author(db, page, fork_id),
        why="commented there")
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + sentence
    assert [event["summary"] for event in metadata["context_events"]] == [sentence]
    # The note's keys (path, node_id, run) ride in the metadata, never in the delivered text.
    details = metadata["context_events"][0].get("details") or {}
    assert details["run"] == fork_id and details["node_id"] == page
    assert str(fork_id) not in content
    # A note is not a wake: the input is queued passive and no wake row is written.
    assert metadata["event_disposition"] == "passive"
    row = db.execute("SELECT delivery_state FROM messages WHERE id=?", (message_id,)).fetchone()
    assert row["delivery_state"] == "queued"
    assert db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'").fetchone()[0] == wakes


def test_a_start_and_end_before_any_input_show_only_the_end(db, digest):
    from core import comment_side_run_runtime as runtime

    artifact_id, _root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_comment_note(fork_id)
    _release(db, fork_id)
    content, metadata, _ = digest(db)
    ended = text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + ended
    assert text.SIDE_RUN_STARTED.split("{")[0] not in content


def test_the_end_replaces_the_start_once_main_has_read_it(db, digest):
    from core import comment_side_run_runtime as runtime

    artifact_id, _root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_comment_note(fork_id)
    first, _, _ = digest(db)
    assert text.SIDE_RUN_STARTED.split("{")[0] in first
    _release(db, fork_id)
    second, _, _ = digest(db)
    assert second == "[PASSIVE CONTEXT DIGEST]\n" + text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))


def test_a_run_that_could_not_start_leaves_no_note(db, digest):
    _artifact, _root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row
    _fail(db, fork_id, no_copy=True)
    content, _, _ = digest(db)
    assert content is None


def test_a_run_refused_after_its_warm_launch_leaves_no_unread_start_note(db, digest):
    """Warm signalled the launch point — the start note was written — then the copy was refused at
    launch and the run ended as no_copy. The same one rule ends the note here: the couldn't-start note
    replaces the start note, so main never reads a stale "is working on" for a run that could not start."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_comment_note(fork_id)  # the launch point's own write
    _fail(db, fork_id, no_copy=True)  # the launch is then refused: a side run has no cold source
    content, _, _ = digest(db)
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + text.SIDE_RUN_NOT_STARTED.format(
        page=public.artifact_name(db, artifact_id), who="the user")


def test_a_review_refused_after_its_warm_launch_leaves_no_unread_start_note(db, digest):
    """The review copy's refusal: warm signalled at the fork's real launch, then the request fails back
    out of 'forked'. Its end note is written as its fork lets go, under the same one rule, so no unread
    start note is left."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_review_note("review-1")  # warm signalled at the fork's real launch
    review_requests.escalate_fork(db, "review-1", reason="no_cold")
    content, _, _ = digest(db)
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + text.SIDE_RUN_ENDED.format(
        page=public.artifact_name(db, artifact_id))


def test_a_run_restarted_after_a_crash_is_still_ended(db, digest):
    """Rule 2's restart case: the start note may still be unread when the process dies, and the end
    arrives when the restarted run lets the page go."""
    from core import comment_side_run_runtime as runtime

    artifact_id, _root, page, fork_id = side_run_page(db)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_comment_note(fork_id)
    _fail(db, fork_id, how="interrupted")
    content, _, _ = digest(db)
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))


def test_main_that_hears_the_end_live_gets_no_end_note(db, digest):
    """Rule 2's other branch: main on related work hears the end in its progress note, so no note is
    written — at the wall too, where the end is the out-of-time line."""
    from core import comment_side_run_runtime as runtime

    seed_thread(db, "owner")
    artifact_id = seed_document(db, "owner")
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page, fork_id = str(node["id"]), "fork-notes"
    db.execute("UPDATE doc_page_claims SET holder='fork', fork_id=? WHERE node_id=?", (fork_id, page))
    db.commit()
    open_turn(db, "owner")
    assert page_claims.main_state(db, "owner", page) == page_claims.RELATED
    digest(db)  # flush whatever the setup journaled
    side_run_notes.start_comment_note(fork_id)
    _fail(db, fork_id, how="out_of_time")
    content, _, _ = digest(db)
    assert content is None or text.SIDE_RUN_ENDED.split("{")[0] not in content


def test_neither_note_wakes_main(db, digest):
    from core import comment_side_run_runtime as runtime

    _artifact, _root, page, fork_id = side_run_page(db)
    wakes = db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'").fetchone()[0]
    side_run_notes.start_comment_note(fork_id)
    _, metadata, _ = digest(db)
    assert metadata["event_disposition"] == "passive"
    _release(db, fork_id)
    _, metadata2, _ = digest(db)
    assert metadata2["event_disposition"] == "passive"
    assert db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%'").fetchone()[0] == wakes


def _review_request(db, artifact_id: str, fork_id: str, node_id: str | None, *, state: str = "forked",
                    created_at: str | None = None) -> None:
    """A request as ``create`` writes it: its state is stamped when it is made."""
    created_at = created_at or utc_now_iso()
    db.execute("INSERT INTO doc_review_requests(id,artifact_id,requester_kind,requester_id,reviewer_thread_id,"
               "client_ids,state,state_changed_at,node_id,fork_id,created_at) "
               "VALUES ('review-1',?,'user','steve','owner','[]',?,?,?,?,?)",
               (artifact_id, state, created_at, node_id, fork_id, created_at))
    db.commit()


@pytest.mark.parametrize("with_task", [True, False])
def test_a_review_copy_leaves_both_notes_whether_or_not_its_page_has_a_task(db, digest, with_task):
    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page if with_task else None)
    digest(db)  # flush the fixture's plan status row so the notes stand alone
    side_run_notes.start_review_note("review-1")
    content, _, _ = digest(db)
    assert content == "[PASSIVE CONTEXT DIGEST]\n" + text.SIDE_RUN_STARTED.format(
        page=public.artifact_name(db, artifact_id), who="steve", why="asked you for a review")
    _submit_review(db, artifact_id)
    content2, _, _ = digest(db)  # the submit's own receipt is in the same digest
    assert content2.count(text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))) == 1


@pytest.mark.parametrize("holds_claim", [True, False])
def test_escalate_fork_leaves_one_artifact_keyed_end_note_with_or_without_a_claim(db, holds_claim):
    """Through the real escalation path: a review fork leaves its one end note, keyed by the artifact as its
    start note was, whether or not it held the page's claim, and no note under a comment run's key."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    if not holds_claim:
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()
    _review_request(db, artifact_id, fork_id, page)
    side_run_notes.start_review_note("review-1")
    review_requests.escalate_fork(db, "review-1", reason="limit")

    ended = text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))
    (count,) = db.execute(
        "SELECT COUNT(*) FROM context_change_journal "
        "WHERE object_kind='thread_context' AND object_id='owner' AND summary=? "
        "AND json_valid(details_json) AND json_extract(details_json,'$.path')=? "
        "AND json_extract(details_json,'$.node_id') IS NULL",
        (ended, artifact_id)).fetchone()
    assert count == 1


def test_a_cancelled_review_fork_keeps_its_fork_id(db):
    """Only an escalation clears the fork id; a cancel leaves it on the request."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page)
    actor = review_requests.ReviewActor("user", "steve", "owner", "owner-token", "Steve")
    review_requests.cancel(db, "review-1", actor)
    row = db.execute("SELECT state, fork_id FROM doc_review_requests WHERE id='review-1'").fetchone()
    assert (row["state"], row["fork_id"]) == ("withdrawn", fork_id)


def _submit_review(db, artifact_id: str) -> None:
    with write_transaction(db, scope="test_side_run_notes") as connection:
        review_lifecycle.submit_without_batch(connection, artifact_id, "owner", fork_end=True)


def _cancel_review(db) -> None:
    review_requests.cancel(db, "review-1", review_requests.ReviewActor("user", "steve", "owner", "owner-token", "Steve"))


def _ended_notes(db, artifact_id: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM context_change_journal WHERE object_kind='thread_context' AND object_id='owner' "
        "AND summary=?", (text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id)),)).fetchone()[0]


def _live_lines(db, fork_id: str) -> int:
    return db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' "
                      "AND id LIKE ?", (f"%:{fork_id}:%",)).fetchone()[0]


def _review_on_mains_page(db, *, holds_claim: bool, only_input: bool) -> tuple[str, str]:
    """A review copy running while main works that same page's task. With ``only_input`` nothing else on the
    task is open, so the review's submit finishes the task. Returns the artifact and the copy's fork id."""
    seed_thread(db, "owner")
    artifact_id, fork_id = seed_document(db, "owner"), "fork-review"
    add_person_comment(db, artifact_id)
    (node,) = feedback_nodes(db, "owner")
    page = str(node["id"])
    if holds_claim:
        db.execute("UPDATE doc_page_claims SET holder='fork', fork_id=? WHERE node_id=?", (fork_id, page))
    else:
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
    if only_input:
        db.execute("UPDATE doc_feedback_batches SET author_kind='agent' WHERE delivered_node_id=?", (page,))
        db.execute("UPDATE doc_comments SET resolved=1 WHERE artifact_id=?", (artifact_id,))
        db.commit()
    open_turn(db, "owner")
    assert page_claims.main_state(db, "owner", page) == page_claims.RELATED
    _review_request(db, artifact_id, fork_id, page)
    side_run_notes.start_review_note("review-1")
    return artifact_id, fork_id


@pytest.mark.parametrize("holds_claim", [True, False])
@pytest.mark.parametrize("end", ["submit", "submit_finishes_task", "escalate", "usage_limit", "cancel"])
def test_main_hears_a_reviews_end_exactly_once(db, holds_claim, end):
    """Every way a review copy ends, while main is on that page's task: main hears it live or reads one end
    note, never neither and never both. A submit that finishes the task leaves main on nothing related, a
    copy that holds no claim tells no one, and a usage limit tells no line, so there main gets the note."""
    artifact_id, fork_id = _review_on_mains_page(db, holds_claim=holds_claim,
                                                 only_input=end == "submit_finishes_task")
    if end.startswith("submit"):
        _submit_review(db, artifact_id)
    elif end == "cancel":
        _cancel_review(db)
    else:
        review_requests.escalate_fork(db, "review-1", reason="limit" if end == "escalate" else end)
    live = _live_lines(db, fork_id)
    assert live == (1 if holds_claim and end in ("submit", "escalate", "cancel") else 0)
    assert live + _ended_notes(db, artifact_id) == 1


@pytest.mark.parametrize("kind", ["comment", "review", "review_without_claim"])
def test_an_end_that_commits_first_leaves_no_start_note(db, monkeypatch, kind):
    """The run ends between the start note's first read and its write. The write reads the run's state again
    under the lock, so main is never told of a run that is over and will get no end note."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    if kind != "comment":
        _review_request(db, artifact_id, fork_id, page)
    if kind == "review_without_claim":
        db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
        db.commit()

    from infra import database
    real = database.write_transaction

    def end_first(connection, **kwargs):
        monkeypatch.setattr(database, "write_transaction", real)
        other = get_db()
        try:
            _fail(other, fork_id) if kind == "comment" else _cancel_review(other)
        finally:
            other.close()
        return real(connection, **kwargs)
    monkeypatch.setattr(database, "write_transaction", end_first)
    if kind == "comment":
        side_run_notes.start_comment_note(fork_id)
    else:
        side_run_notes.start_review_note("review-1")

    assert db.execute("SELECT COUNT(*) FROM context_change_journal WHERE object_kind='thread_context' "
                      "AND json_valid(details_json) AND json_extract(details_json,'$.run')=?",
                      (fork_id,)).fetchone()[0] == 0


# --- the launch point's write, off the loop ------------------------------------------------------------------


@dataclass(frozen=True)
class _WarmRequest:
    """A side run's request as ``runtime._request`` builds it: the instruction, and no cold source."""

    fork_id: str
    thread_id: str
    target: object
    instruction: str
    cold_source: object = None
    binary: str | None = "harness-binary"
    reasoning_effort: str | None = None
    vendor_account_id: str | None = None
    warm_source: object = None


def _warm_launch(db, monkeypatch):
    """Drive ``runtime._invoke`` through a recorded warm launch: the copy and the fork launch stand in,
    and every ``run_in_db`` call is recorded (and run inline, so the test reads the journal it wrote).
    Returns the recorded note writers and whether the run's start note was committed at the launch."""
    from core import comment_side_run_runtime as runtime
    from core import fork_last_send, fork_runtime

    _artifact, _root, page, fork_id = side_run_page(db)
    writers: list[str] = []
    committed_at_launch: list[bool] = []

    async def last_send(thread_id, *, target, binary):
        return SimpleNamespace(name="copy")

    async def invoke_fork(request, cancel_event, *, kind):
        committed_at_launch.append(db.execute(
            "SELECT 1 FROM context_change_journal WHERE object_kind='thread_context' AND json_valid(details_json) "
            "AND json_extract(details_json,'$.run')=?", (fork_id,)).fetchone() is not None)
        return SimpleNamespace(raw_body="done")

    def spy(fn, *args, **kwargs):
        writers.append(fn.__name__)
        return fn(*args, **kwargs)

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke_fork)
    monkeypatch.setattr("infra.db_async.run_in_db", spy)

    request = _WarmRequest(fork_id, "owner", _target("claude-code"), "Answer the comments.", None)
    asyncio.run(runtime._invoke(fork_id, request, asyncio.Event()))
    runtime._forget(fork_id)
    return fork_id, writers, committed_at_launch


def test_the_comment_start_note_is_written_off_the_loop_and_before_the_fork_launches(db, monkeypatch):
    """The launch callback's note write goes through run_in_db — off the event loop — and is committed
    before the fork launches, so the end note's lookup can never run before the start note."""
    _fork_id, writers, committed_at_launch = _warm_launch(db, monkeypatch)
    assert writers == ["start_comment_note"]
    assert committed_at_launch == [True]


def test_a_start_note_that_raises_still_launches_the_run(db, monkeypatch):
    """The note write's error handling is unchanged: logged, never raised into the run. A write that
    raises leaves the run launched, and the page without a note."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("note write failed")
    monkeypatch.setattr(side_run_notes, "write_start_note", boom)
    fork_id, _writers, committed_at_launch = _warm_launch(db, monkeypatch)
    assert committed_at_launch == [False]  # the run launched; its note write failed and was logged
    assert db.execute("SELECT 1 FROM context_change_journal WHERE object_kind='thread_context' "
                      "AND json_valid(details_json) AND json_extract(details_json,'$.run')=?",
                      (fork_id,)).fetchone() is None


def test_the_review_start_note_is_written_off_the_loop(db, monkeypatch):
    """The review copy's launch callback writes its note through run_in_db too, off the event loop."""
    import inspect
    from dataclasses import replace

    from core import artifact_review_runtime as review_runtime
    from core import fork_last_send
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND

    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page)
    writers: list[tuple] = []

    def spy(fn, *args, **kwargs):
        writers.append((fn.__name__, args))
        return fn(*args, **kwargs)
    monkeypatch.setattr("infra.db_async.run_in_db", spy)

    async def bound(request):
        return request

    async def noop_end(request_id, result=None):
        return None

    monkeypatch.setattr(review_runtime, "ARTIFACT_REVIEW_KIND",
                        replace(ARTIFACT_REVIEW_KIND, usage_binder=bound, end_handler=noop_end))

    async def fake_invoke(cold, cancel_event, kind, *, started=lambda mode, case="": None):
        result = started("warm")
        if inspect.isawaitable(result):
            await result
        return SimpleNamespace(raw_body="done")
    monkeypatch.setattr(fork_last_send, "invoke", fake_invoke)

    asyncio.run(review_runtime._review("review-1", SimpleNamespace(), asyncio.Event(), "no_cold"))

    assert ("start_review_note", ("review-1",)) in writers


def _review_launch(db, monkeypatch, *, copies: list, refusals: list, cold_source: object):
    """Drive ``_review`` through the real ``fork_last_send.invoke``: only the copy lookup and the fork launch
    stand in. A launch raises the next of ``refusals``; the review that runs is submitted at its end. Returns
    the artifact, the start notes in the journal at each launch, and the reasons it was handed back for."""
    from dataclasses import replace

    from core import artifact_review_runtime as review_runtime
    from core import fork_last_send, fork_runtime
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND

    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page)
    at_launch: list[int] = []
    handed_back: list[str] = []

    async def last_send(thread_id, *, target, binary):
        return copies.pop(0)

    async def invoke_fork(request, cancel_event, *, kind):
        at_launch.append(_started_notes(db, artifact_id))
        if refusals:
            raise refusals.pop(0)
        return SimpleNamespace(raw_body="done")

    async def bound(request):
        return request

    async def submitted(request_id, result=None):
        _submit_review(db, artifact_id)

    async def failed(request_id, error=None, **kwargs):
        handed_back.append(str(error))

    async def run_in_db(fn, *args, **kwargs):  # awaitable, as the real one: a write nobody awaits never lands
        return fn(*args, **kwargs)

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke_fork)
    monkeypatch.setattr("infra.db_async.run_in_db", run_in_db)
    monkeypatch.setattr(review_runtime, "ARTIFACT_REVIEW_KIND", replace(
        ARTIFACT_REVIEW_KIND, usage_binder=bound, end_handler=submitted, limit_or_failure_handler=failed))

    request = _WarmRequest(fork_id, "owner", _target("claude-code"), "Review the page.", cold_source)
    asyncio.run(review_runtime._review("review-1", request, asyncio.Event(), "no_cold"))
    return artifact_id, at_launch, handed_back


def _started_notes(db, artifact_id: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM context_change_journal WHERE object_kind='thread_context' AND object_id='owner' "
        "AND summary=?", (text.SIDE_RUN_STARTED.format(
            page=public.artifact_name(db, artifact_id), who="steve", why="asked you for a review"),)).fetchone()[0]


@pytest.mark.parametrize("launch", ["cold", "cold_after_warm"])
def test_a_review_that_starts_cold_leaves_one_start_note_and_one_end_note(db, monkeypatch, launch):
    """Main hears of a review copy however it launched. The start note is in the journal before the cold launch,
    and a refused copy's note is the run's one note, not a second."""
    from core.fork_last_send import ANOTHER_ACCOUNT
    from core.fork_types import WarmForkUnusable

    copies, refusals, launches = ["nothing_sent"], [], [1]
    if launch == "cold_after_warm":
        copies, launches = [SimpleNamespace(name="copy")], [1, 1]
        refusals = [WarmForkUnusable(ANOTHER_ACCOUNT, reason=ANOTHER_ACCOUNT)]
    artifact_id, at_launch, handed_back = _review_launch(
        db, monkeypatch, copies=copies, refusals=refusals, cold_source=object())

    assert (at_launch, handed_back) == (launches, [])
    assert (_started_notes(db, artifact_id), _ended_notes(db, artifact_id)) == (1, 1)


def test_a_review_with_no_copy_and_no_cold_source_leaves_no_note(db, monkeypatch):
    """It never launched, so main has nothing to hear."""
    artifact_id, at_launch, handed_back = _review_launch(
        db, monkeypatch, copies=["nothing_sent"], refusals=[], cold_source=None)

    assert (at_launch, len(handed_back)) == ([], 1)
    assert (_started_notes(db, artifact_id), _ended_notes(db, artifact_id)) == (0, 0)


# --- the one rule's lookup, its author, and its index ------------------------------------------------------


def test_the_end_note_lookup_reads_the_journal_object_index(db):
    """The query ``side_run_notes.start_note_exists`` runs, pinned here so the plan stays an index
    search on the journal's object columns, never a full scan."""
    query = ("SELECT created_at, details_json FROM context_change_journal "
             "WHERE object_kind='thread_context' AND object_id=? ORDER BY seq DESC")
    plan = [str(row["detail"]) for row in
            db.execute("EXPLAIN QUERY PLAN " + query, ("owner",)).fetchall()]
    assert any("idx_context_changes_object" in detail for detail in plan)
    assert not any(detail.startswith("SCAN context_change_journal") for detail in plan)


class _CountingConnection:
    """A connection stand-in that counts the journal rows a lookup draws from its cursor, so a test can
    assert a read bound by rows read rather than by timing."""

    def __init__(self, db, counter: list):
        self._db = db
        self._counter = counter

    def execute(self, sql, params=()):
        return _CountingCursor(self._db.execute(sql, params), self._counter)


class _CountingCursor:
    def __init__(self, cursor, counter: list):
        self._cursor = cursor
        self._counter = counter

    def __iter__(self):
        for row in self._cursor:
            self._counter[0] += 1
            yield row


def test_the_end_note_lookup_reads_only_the_rows_since_the_start(db):
    """M3: the lookup is bounded by the run's own start. A thread carrying many older notes and no start
    note for this run draws only the rows at or after the start before concluding the run never started —
    counted here through a connection that counts the rows the lookup reads, so the bound is asserted by
    rows read, not by timing. Before the fix the lookup had no bound and drew every older row."""
    seed_thread(db, "m3-lookup")
    since = "2026-12-17T00:00:00+00:00"
    for _ in range(50):
        db.execute(
            "INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,details_json,created_at) "
            "VALUES ('thread_context','m3-lookup','updated',?,?,?)",
            ("an older note", json.dumps({"path": "doc", "run": "older-run"}), "2026-12-15T00:00:00+00:00"))
    db.commit()

    counter = [0]
    found = side_run_notes.start_note_exists(_CountingConnection(db, counter), "m3-lookup", "this-run", since)
    assert found is False
    assert counter[0] <= 2  # the newest row predates the start: the walk stops at once, not 50 rows deep


@pytest.mark.parametrize("launched", [True, False])
def test_a_review_that_waited_reads_only_the_rows_since_its_copy_launched(db, monkeypatch, launched):
    """A review can wait on its page task long before its copy launches. Both lookups are bounded by the
    launch, not the request, so the rows written while it waited are never read, whether the copy
    launched and ended or was refused with no start note. The one rule still holds in both."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    _review_request(db, artifact_id, fork_id, page, state="handed_back", created_at="2026-01-01T00:00:00+00:00")
    for _ in range(50):
        db.execute(
            "INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,details_json,created_at) "
            "VALUES ('thread_context','owner','updated','written while it waited',?,?)",
            (json.dumps({"path": "doc", "run": "another-run"}), "2026-01-02T00:00:00+00:00"))
    db.commit()
    counter, lookup = [0], side_run_notes.start_note_exists
    monkeypatch.setattr(side_run_notes, "start_note_exists",
                        lambda connection, *args: lookup(_CountingConnection(connection, counter), *args))

    with write_transaction(db, scope="test_side_run_notes") as connection:
        review_lifecycle.transition(connection, "review-1", "forked")
    if launched:
        side_run_notes.start_review_note("review-1")
    review_requests.escalate_fork(db, "review-1", reason="no_cold")

    assert 1 <= counter[0] <= 4  # at most two lookups, each stopping at the first row older than the launch
    ended = text.SIDE_RUN_ENDED.format(page=public.artifact_name(db, artifact_id))
    (notes,) = db.execute("SELECT COUNT(*) FROM context_change_journal WHERE object_id='owner' AND summary=?",
                          (ended,)).fetchone()
    assert notes == (1 if launched else 0)


def test_batch_author_names_the_batches_author_and_falls_back_to_someone(db):
    seed_thread(db, "agent-thread", title="Priya's analyst")
    artifact_id, _root, page, fork_id = side_run_page(db)
    # The run's oldest given batch is the fixture's person comment, whose author is the reserved UI
    # principal: the existing owner label reads "the user".
    assert side_run_notes.batch_author(db, page, fork_id) == "the user"
    # An agent author reads as the agent's thread title.
    db.execute("UPDATE doc_feedback_batches SET author_kind='agent', author_id='agent-thread' "
               "WHERE delivered_node_id=? AND given_run=?", (page, fork_id))
    db.commit()
    assert side_run_notes.batch_author(db, page, fork_id) == "Priya's analyst"
    # A person author who is not the reserved principal reads "someone".
    db.execute("UPDATE doc_feedback_batches SET author_kind='user', author_id='steve' "
               "WHERE delivered_node_id=? AND given_run=?", (page, fork_id))
    db.commit()
    assert side_run_notes.batch_author(db, page, fork_id) == "someone"


@pytest.mark.parametrize("run", ["comment", "review"])
def test_the_notes_scan_no_growing_table(db, monkeypatch, run):
    """Every read a run's two notes add, start to end, is an index search on the tables that grow for good:
    the requests, the batches and the journal. Read off the statements that ran, not a copy of them."""
    artifact_id, _root, page, fork_id = side_run_page(db)
    if run == "review":
        _review_request(db, artifact_id, fork_id, page)
    statements: list[str] = []
    tables = ("doc_review_requests", "doc_feedback_batches", "context_change_journal")

    def traced():
        connection = get_db()
        connection.set_trace_callback(statements.append)
        return connection
    monkeypatch.setattr("infra.database.get_db", traced)
    ending = traced()
    try:
        if run == "comment":
            side_run_notes.start_comment_note(fork_id)
            _fail(ending, fork_id)
        else:
            side_run_notes.start_review_note("review-1")
            review_requests.escalate_fork(ending, "review-1", reason="limit")
    finally:
        ending.close()
    reads = {sql for sql in statements if sql.lstrip().upper().startswith("SELECT") and any(t in sql for t in tables)}
    assert reads
    scans = [(sql, str(row["detail"])) for sql in reads for row in db.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
             if str(row["detail"]).startswith("SCAN") and any(t in sql for t in tables)
             and not str(row["detail"]).startswith("SCAN json")]
    assert scans == []


# --- the wrap-up line -------------------------------------------------------------------------------------


def test_the_hard_stop_wording_names_the_real_wall():
    from core import comment_side_run_runtime as runtime

    assert 30 == runtime.SIDE_RUN_WALL_SECONDS // 60


def test_the_out_of_time_lines_name_the_wall_they_are_given():
    """The text takes the wall's minutes from its caller. At thirty it is byte-identical to the design's rows."""
    assert text.side_run_stopped(doc="the brief", task="t", at_limit=False, open_lines="", wall_minutes=30) == (
        "A side run of yours on the brief ran out of its 30 minutes. What it wrote stays.")
    assert text.progress_end(finished=False, open_lines="", wall_minutes=30) == (
        "- ran out of its 30 minutes. What it wrote stays, and the page is yours now.")


@pytest.mark.parametrize("related", [True, False])
def test_a_run_stopped_at_its_wall_names_the_wall_the_runtime_enforces(db, monkeypatch, related):
    """Moving the runtime's wall moves what main is told, live on related work and at its next break otherwise."""
    from core import comment_side_run_runtime as runtime

    monkeypatch.setattr(runtime, "SIDE_RUN_WALL_SECONDS", 45 * 60)
    _artifact, _root, page, fork_id = side_run_page(db)
    monkeypatch.setattr(page_claims, "main_state",
                        lambda *_args: page_claims.RELATED if related else page_claims.UNRELATED)
    _fail(db, fork_id, how="out_of_time")
    told = [str(row[0]) for row in db.execute("SELECT content FROM messages WHERE thread_id='owner'")]
    assert any("ran out of its 45 minutes." in line for line in (told if related else _news(db, page)))


def test_the_wrap_up_line_rides_the_first_result_at_25_minutes_and_once(db, monkeypatch):
    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)
    first = _run_executor(fork_id, monkeypatch=monkeypatch)
    assert first.startswith("done\n\nThis side run stops in about 5 minutes.")
    assert _run_executor(fork_id, monkeypatch=monkeypatch) == "done"  # the once-flag is consumed


def test_the_wrap_up_line_is_exactly_the_designs(db, monkeypatch):
    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60)
    result = _run_executor(fork_id, monkeypatch=monkeypatch)
    assert result.split("\n\n", 1)[1] == (
        "This side run stops in about 5 minutes. Finish the comment you're on if you can. If you can't, "
        "first add what's left as a follow-up to this page's task, then reply with what's done and what's "
        "left: once you reply, that comment counts as answered. Don't start another comment; your main run "
        'takes the ones you leave. Then end with your "For the agent:" note.')


def test_the_wrap_up_never_names_zero_minutes(db, monkeypatch):
    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 29 * 60 + 50)
    assert "in about 1 minute" in _run_executor(fork_id, monkeypatch=monkeypatch)


def test_the_wrap_up_line_says_one_minute_when_one_is_left(db, monkeypatch):
    """The design text's grammar at one minute left: "about 1 minute", never "1 minutes"."""
    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 29 * 60 + 10)  # 50 seconds left: one minute, and never zero
    result = _run_executor(fork_id, monkeypatch=monkeypatch)
    assert "in about 1 minute." in result
    assert "1 minutes" not in result


def test_no_wrap_up_before_25_minutes_or_at_the_wall(db, monkeypatch):
    from core import comment_side_run_runtime as runtime

    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 24 * 60)
    assert _run_executor(fork_id, monkeypatch=monkeypatch) == "done"
    _started_at(fork_id, runtime.SIDE_RUN_WALL_SECONDS)
    assert _run_executor(fork_id, monkeypatch=monkeypatch) == "done"


def test_the_wrap_up_rides_an_error_result_too(db, monkeypatch):
    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)
    result = _run_executor(fork_id, result="Error: the tool broke", monkeypatch=monkeypatch)
    assert result.startswith("Error: the tool broke\n\nThis side run stops in about 5 minutes.")


def _media():
    from core.media_reads import IMAGE_KIND, MediaReadReference

    return MediaReadReference(path="/workspace/a.png", mime_type="image/png", kind=IMAGE_KIND, byte_size=3,
                              sha256="0" * 64)


def test_the_wrap_up_keeps_what_the_result_carries(db, monkeypatch):
    """The line is added below the text only: the tool's own verdict, a connected app's stamp and a picture
    all reach the harness as they do without it, so a picture is still delivered and the call is still
    recorded as what it was."""
    from core.media_reads import MediaToolResult
    from infra.tool_result_errors import ToolResultText, is_error_result, reported_failure
    from tools.mcp_stamp import ConnectedAppResult, result_stamp

    _artifact, _root, page, fork_id = side_run_page(db)

    def wrapped(result):
        _started_at(fork_id, 25 * 60 + 1)
        carried = _run_executor(fork_id, result=result, monkeypatch=monkeypatch)
        assert carried.startswith(f"{result}\n\nThis side run stops in about 5 minutes.")
        return carried

    assert is_error_result(wrapped(ToolResultText("No such file", True))) is True
    assert is_error_result(wrapped(ToolResultText("Error handling: a chapter", False))) is False
    stamp = {"mcp_app": "calendar", "mcp_tool": "list"}
    app = wrapped(ConnectedAppResult("Not found", stamp, True))
    assert (result_stamp(app), reported_failure(app)) == (stamp, True)
    picture = _media()
    assert wrapped(MediaToolResult("[Image: a.png]", picture)).media is picture


def test_a_refusal_does_not_consume_the_wrap_up(db, monkeypatch):
    from core import comment_side_run_runtime as runtime
    from core.comment_side_run_kind import execute_side_run_tool
    from core.fork_runtime import ForkToolRefused

    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)

    def refuse(*_args, **_kwargs):
        raise PermissionError("This side run can change only the page.")
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", refuse)

    async def _no_record(_fork, _tool, _args):
        return None
    monkeypatch.setattr(runtime, "record_step", _no_record)
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    with pytest.raises(ForkToolRefused):
        asyncio.run(execute_side_run_tool(SimpleNamespace(tools=SimpleNamespace(execute=None)),
                                          "email_search", {"query": "x"}, asyncio.Event(), request))
    # The refusal left the once-flag untouched: the next non-refused result still carries the line.
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", lambda *a, **k: None)
    assert "This side run stops in about 5 minutes" in _run_executor(fork_id, monkeypatch=monkeypatch)


def test_the_wrap_up_rides_the_native_harness_path(db, monkeypatch):
    from core import comment_side_run_runtime as runtime
    from core import fork_native_tools as native
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)

    async def _no_record(_fork, _tool, _args):
        return None
    monkeypatch.setattr(runtime, "record_step", _no_record)
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", lambda *a, **k: None)

    async def _fits(*_args, **_kwargs):
        return True
    monkeypatch.setattr(native, "input_fits_off_loop", _fits)

    class Registry:
        async def execute(self, name, arguments):
            return "done"

    call = SimpleNamespace(name="email_search", arguments={"query": "x"}, id="call-1")
    response = SimpleNamespace(content=None, tool_calls=[call], reasoning_content=None)
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    messages: list = []
    assert asyncio.run(native.run_tool_calls(SimpleNamespace(tools=Registry()), response, messages,
                                             asyncio.Event(), request, [], kind=COMMENT_SIDE_RUN_KIND))
    assert messages[-1]["content"].startswith("done\n\nThis side run stops in about 5 minutes.")


def test_the_wrap_up_rides_the_codex_harness_path(db, monkeypatch):
    from core import comment_side_run_runtime as runtime
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)

    async def _no_record(_fork, _tool, _args):
        return None
    monkeypatch.setattr(runtime, "record_step", _no_record)
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", lambda *a, **k: None)

    class Registry:
        async def execute(self, name, arguments):
            return "done"

    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None)
    result = asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, Registry(), asyncio.Event(),
                                           "email_search", {"query": "x"}))
    assert result.startswith("done\n\nThis side run stops in about 5 minutes.")


@pytest.mark.asyncio
@pytest.mark.parametrize("with_picture", [False, True])
async def test_the_wrap_up_rides_the_claude_code_harness_path(db, monkeypatch, with_picture):
    from core import comment_side_run_runtime as runtime
    from core import fork_cc_bridge
    from core.media_reads import MediaToolResult
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_runtime import ForkHandle
    from subagents import harness_tool_bridge

    _artifact, _root, page, fork_id = side_run_page(db)
    _started_at(fork_id, 25 * 60 + 1)

    async def _no_record(_fork, _tool, _args):
        return None
    monkeypatch.setattr(runtime, "record_step", _no_record)
    monkeypatch.setattr("doceditor.side_run_scope.authorize_tool", lambda *a, **k: None)

    async def _execute(_registry, *, fork_policy, name, arguments, **_kwargs):
        return await fork_policy.execute(name, arguments)
    monkeypatch.setattr(harness_tool_bridge, "execute_tool", _execute)

    picture = _media() if with_picture else None

    class Registry:
        async def execute(self, name, arguments):
            return MediaToolResult("done", picture) if with_picture else "done"

    async def run(operation, call_id, name, arguments):
        return await operation()

    task = asyncio.create_task(asyncio.Event().wait())
    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", target=SimpleNamespace(catalog_id="test-model"))
    handle = ForkHandle(task, asyncio.Event(), "owner", kind=COMMENT_SIDE_RUN_KIND,
                        tool_executor=run, request=request, tool_registry=Registry())
    try:
        result = await fork_cc_bridge.execute(
            handle, {"name": "email_search", "arguments": {"query": "x"}, "provider_tool_call_id": "call-1"})
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert result.startswith("done\n\nThis side run stops in about 5 minutes.")
    assert getattr(result, "media", None) is picture


# --- the scenarios the wrap-up instructs, which the change must not move ----------------------------------


def test_a_half_done_reply_plus_a_follow_up_leaves_the_task_done_and_the_follow_up_open(db, started):
    _artifact, _root, page, fork_id = side_run_page(db)
    _answer_all(db, page)
    follow = _add_follow_up(db, page, "Finish the remaining comments")
    _release(db, fork_id, settle=True)
    assert _state(db, page) in public.TERMINAL_STATES
    assert _state(db, follow) not in public.TERMINAL_STATES


def test_comments_a_run_never_started_keep_the_task_open_and_start_no_run(db, started):
    _artifact, _root, page, fork_id = side_run_page(db)
    _release(db, fork_id)  # the run was given the comment and never answered it
    assert _state(db, page) not in public.TERMINAL_STATES
    assert started == [fork_id]  # no run started again


def test_a_comment_during_the_wrap_up_gets_one_new_run_afterwards_holding_everything_open(db, started):
    artifact_id, root, page, fork_id = side_run_page(db)
    person_reply(db, artifact_id, root["id"])  # lands while the run holds the page, never given to it
    _release(db, fork_id)
    assert len(started) == 2  # exactly one new run started
    claim = page_claims.holder(db, page)
    assert (claim["holder"], claim["fork_id"]) == ("fork", started[1])


def test_a_run_stopped_after_the_follow_up_and_before_the_reply_leaves_the_comment_open(db, started):
    from core import comment_side_run_runtime as runtime

    _artifact, _root, page, fork_id = side_run_page(db)
    follow = _add_follow_up(db, page, "Finish the remaining comments")
    asyncio.run(runtime.record_step(fork_id, "add_follow_up", {"id": follow, "title": "Finish the remaining comments"}))
    _fail(db, fork_id, how="failed", follow_ups=runtime._follow_ups.get(fork_id, ()))
    assert _state(db, follow) not in public.TERMINAL_STATES  # the follow-up exists
    assert _state(db, page) not in public.TERMINAL_STATES  # the comment is still open
    news = "\n".join(_news(db, page))
    assert "Finish the remaining comments" in news


# --- wrapped_up on the run's end record --------------------------------------------------------------------


def test_a_run_that_heard_its_wrap_up_records_it(db):
    _artifact, _root, page, fork_id = side_run_page(db)
    _release(db, fork_id, settle=True, wrapped_up=True)
    (_, attrs), = _events(db, "document.side_run.ended")
    assert attrs["wrapped_up"] == "true"


def test_a_run_without_the_wrap_up_records_false(db):
    _artifact, _root, page, fork_id = side_run_page(db)
    _release(db, fork_id, settle=True)
    (_, attrs), = _events(db, "document.side_run.ended")
    assert attrs["wrapped_up"] == "false"


def test_the_runtime_records_a_heard_wrap_up(db, monkeypatch):
    from core import comment_side_run_runtime as runtime

    async def drive(threads):
        return None
    monkeypatch.setattr(runtime, "_drive", drive)
    _artifact, _root, page, fork_id = side_run_page(db)
    runtime._done.add(fork_id)
    try:
        asyncio.run(runtime.ended(fork_id))
    finally:
        runtime._done.discard(fork_id)
    (_, attrs), = _events(db, "document.side_run.ended")
    assert attrs["wrapped_up"] == "true"