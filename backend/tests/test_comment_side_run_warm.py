"""A page side run starts as an exact copy of the agent's last send, whatever its turn is doing, and its end
line says how it started. Where the copy comes from, per harness: ``test_fork_last_send``."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import seed_thread
from history.types import HistoryBoundary
from infra.database import get_db
from infra.time import utc_now
from test_checkpoint_provider_adapters import _target

FORK = "side-run-warm"
BOUNDARY = HistoryBoundary("owner", 0, 7, "message-7")


@dataclass(frozen=True)
class _Request:
    fork_id: str
    thread_id: str
    target: object
    instruction: str
    cold_source: object
    binary: str | None = "harness-binary"
    reasoning_effort: str | None = None
    vendor_account_id: str | None = None
    warm_source: object = None


def _cold(harness: str) -> _Request:
    return _Request(FORK, "owner", _target(harness), "Answer the comments on Design.", SimpleNamespace())


def _turn(db, turn_id: str, *, running: bool = False, ended_seconds_ago: int = 0) -> None:
    ended = None if running else (utc_now() - timedelta(seconds=ended_seconds_ago)).isoformat()
    db.execute(
        "INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch) "
        "VALUES (?, 'owner', 0, 'test/model', ?, 't', ?, 'test')",
        (turn_id, "running" if running else "completed", ended),
    )
    db.commit()


@pytest.fixture
def owner(isolated_db):
    from core import comment_side_run_runtime as runtime

    db = get_db()
    seed_thread(db, "owner")
    db.commit()
    yield db
    db.close()
    runtime._forget(FORK)


@pytest.fixture
def harness(monkeypatch):
    """The copy and the fork launch, recorded instead of run."""
    from core import fork_last_send, fork_runtime

    seen = SimpleNamespace(copies=[], invoked=[], source=SimpleNamespace(name="copy"), raises=[])

    async def last_send(thread_id, *, target, binary):
        seen.copies.append((thread_id, target.harness, binary))
        return seen.source

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        seen.invoked.append(request)
        if seen.raises:
            raise seen.raises.pop(0)
        return SimpleNamespace(raw_body="done")

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    return seen


def _invoke(request):
    from core import comment_side_run_runtime as runtime

    return asyncio.run(runtime._invoke(FORK, request, asyncio.Event()))


@pytest.mark.parametrize("harness_name", ["claude-code", "codex"])
@pytest.mark.parametrize("turns", ["none", "idle_for_an_hour", "just_ended", "running"])
def test_a_side_run_starts_from_the_agent_s_last_send_whatever_its_turn_is_doing(
        owner, harness, harness_name, turns, caplog):
    """No turn state, cache age or running turn decides it: every start takes the copy."""
    from core import comment_side_run_runtime as runtime

    if turns == "idle_for_an_hour":
        _turn(owner, "last", ended_seconds_ago=3600)
    elif turns == "just_ended":
        _turn(owner, "last", ended_seconds_ago=30)
    elif turns == "running":
        _turn(owner, "last", ended_seconds_ago=3600)
        _turn(owner, "now", running=True)
    cold = _cold(harness_name)

    _invoke(cold)

    assert harness.copies == [("owner", harness_name, "harness-binary")]
    (request,) = harness.invoked
    # The copy is the cold request with the agent's own send added and nothing else changed:
    # the side run's instruction is the only new input after it.
    assert request.warm_source is harness.source
    assert replace(request, warm_source=None) == cold
    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        runtime._log_end(owner, FORK, "clean")
    assert f"comment side run end fork_id={FORK} outcome=clean trigger=agent start=warm " in caplog.text


def test_a_side_run_with_no_copy_starts_cold_and_its_end_line_says_so(owner, harness):
    from core import comment_side_run_runtime as runtime

    harness.source = "nothing_sent"
    cold = _cold("claude-code")

    _invoke(cold)

    assert harness.invoked == [cold] and runtime._start_mode[FORK] == "cold"


def test_a_copy_that_does_not_fit_runs_cold_once_before_any_write(owner, harness):
    from core import comment_side_run_runtime as runtime
    from core.fork_types import WarmForkUnusable

    cold = _cold("claude-code")
    harness.raises = [WarmForkUnusable("initial input exceeds selected context window")]

    assert _invoke(cold).raw_body == "done"

    warm, again = harness.invoked
    assert warm.warm_source is harness.source and again is cold
    assert runtime._start_mode[FORK] == "cold_after_warm"


def test_a_warm_run_that_already_wrote_is_not_run_again(owner, harness):
    from collections import Counter

    from core import comment_side_run_runtime as runtime
    from core.fork_types import WarmForkUnusable

    runtime._steps[FORK] = Counter({"doc_comment_create": 1})
    harness.raises = [WarmForkUnusable("context truncated mid-run")]

    with pytest.raises(WarmForkUnusable):
        _invoke(_cold("claude-code"))

    assert len(harness.invoked) == 1


def test_the_copy_a_side_run_launches_is_byte_identical_while_the_agent_keeps_writing(
        owner, monkeypatch, tmp_path):
    """The Claude Code copy is frozen with its digest when taken and re-read at launch: what the agent's
    running turn appends comes after it and doesn't change it, and a changed copy is never launched."""
    from core import fork_cc, fork_last_send, fork_runtime
    from core.fork_types import WARM_PREFIX_CHANGED, WarmForkUnusable

    transcript = tmp_path / "session.jsonl"
    prefix = b'{"type":"user","n":1}\n{"type":"assistant","n":2}\n'
    transcript.write_bytes(prefix)
    source = fork_cc.CCWarmSource(
        "owner", BOUNDARY, "session", str(transcript), len(prefix), hashlib.sha256(prefix).hexdigest(),
        SimpleNamespace(mcp_config="/tools.json"), None,
    )
    launched = []

    async def last_send(*_args, **_kwargs):
        return source

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        with transcript.open("ab") as stream:  # the agent's turn keeps writing after the copy is taken
            stream.write(b'{"type":"user","n":3}\n')
        _snapshot_id, snapshot = fork_cc._snapshot(request.warm_source)
        launched.append((request, snapshot.read_bytes()))
        return SimpleNamespace(raw_body="done")

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    _turn(owner, "now", running=True)
    cold = _cold("claude-code")

    _invoke(cold)

    ((request, launched_prefix),) = launched
    assert launched_prefix == prefix
    assert request.instruction == cold.instruction
    transcript.write_bytes(b'{"type":"user","n":9}\n{"type":"assistant","n":2}\n')
    with pytest.raises(WarmForkUnusable, match="prefix changed") as refused:
        fork_cc._snapshot(source)
    assert refused.value.reason == WARM_PREFIX_CHANGED


@pytest.fixture
def claimed(isolated_db, monkeypatch, harness):
    """A side run's committed claim on a page while the owner works on something else, ready to ``start``:
    the agent's model resolves, and its spend binding and tool registry are stood in for."""
    from core import comment_side_run_runtime as runtime
    from doceditor import page_claims
    from page_claim_helpers import side_run_page

    async def bound(request):
        return request

    monkeypatch.setattr(page_claims, "start_side_run", lambda _fork_id: None)
    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: _target("claude-code"))
    monkeypatch.setattr("core.fork_render.fork_binary", lambda *_args, **_kwargs: "harness-binary")
    monkeypatch.setattr("subagents.harness_tool_bridge.build_tool_registry", lambda _working_dir: None)
    monkeypatch.setattr(runtime, "bind_usage", bound)
    db = get_db()
    _artifact, _root, page, fork_id = side_run_page(db)
    yield SimpleNamespace(db=db, page=page, fork_id=fork_id)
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


def _end_line(caplog, fork_id: str) -> str:
    (line,) = [record.getMessage() for record in caplog.records
               if record.getMessage().startswith(f"comment side run end fork_id={fork_id} ")]
    return line


def _long_history(db, rows: int) -> None:
    db.executemany(
        "INSERT INTO messages(id,thread_id,role,content,created_at,seq,delivery_state) "
        "VALUES (?,'owner','user','body','t0',?,'delivered')",
        [(f"long-{seq}", 100_000 + seq) for seq in range(rows)],
    )
    db.commit()


@pytest.mark.parametrize("history", ["no_sealed_boundary", "over_the_cold_tail_cap"])
def test_a_side_run_starts_from_the_copy_when_no_cold_start_can_be_built(claimed, harness, history, caplog):
    """Reading the agent's history for a cold start is no condition of starting: with no sealed boundary, or
    more history than a cold start reads, the run still starts from the agent's last send."""
    from core.artifact_review_source import REVIEW_TAIL_MAX_ROWS

    if history == "over_the_cold_tail_cap":
        _long_history(claimed.db, REVIEW_TAIL_MAX_ROWS + 1)
    caplog.set_level(logging.INFO, logger="core.comment_side_run_runtime")

    _start(claimed.fork_id)

    (request,) = harness.invoked
    assert request.warm_source is harness.source and request.cold_source is None
    reason = "history_tail_bound" if history == "over_the_cold_tail_cap" else "no_sealed_boundary"
    assert f" outcome=clean trigger=person start=warm start_case=- no_cold={reason} " in _end_line(
        caplog, claimed.fork_id)


def test_a_checkpoint_too_large_for_a_cold_start_reaches_the_side_run_s_end_line(claimed, harness, caplog,
                                                                                 monkeypatch):
    """The shared cold-source step's reason for a checkpoint that leaves the window no room is the side run's
    own: it starts from the copy and its end line names that reason."""
    from dataclasses import replace
    from core.artifact_review_source import CHECKPOINT_TOO_LARGE
    from test_review_fork_cold_request import _large_checkpoint

    _large_checkpoint(claimed.db, "owner")
    small = replace(_target("claude-code"), context_window=32_768)
    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: small)
    caplog.set_level(logging.INFO, logger="core.comment_side_run_runtime")

    _start(claimed.fork_id)

    (request,) = harness.invoked
    assert request.warm_source is harness.source and request.cold_source is None
    assert f" start=warm start_case=- no_cold={CHECKPOINT_TOO_LARGE} " in _end_line(caplog, claimed.fork_id)


@pytest.mark.parametrize("copy", ["none_made", "refused_at_launch"])
def test_a_side_run_with_no_cold_start_and_no_usable_copy_fails_after_trying_the_copy(claimed, harness, copy, caplog):
    """Where the run would have gone cold it fails instead: the page is let go, nothing ran cold and nothing
    was written, and the end line names why."""
    from doceditor import page_claims
    from core.fork_types import WarmForkUnusable

    if copy == "none_made":
        harness.source = "nothing_sent"
    else:
        harness.raises = [WarmForkUnusable("initial input exceeds selected context window")]
    caplog.set_level(logging.INFO, logger="core.comment_side_run_runtime")

    _start(claimed.fork_id)

    assert harness.copies == [("owner", "claude-code", "harness-binary")]
    assert all(request.warm_source is not None for request in harness.invoked)
    assert len(harness.invoked) == (0 if copy == "none_made" else 1)
    claim = page_claims.holder(claimed.db, claimed.page)
    assert claim is None or claim["holder"] != page_claims.FORK
    case = "nothing_sent" if copy == "none_made" else "warm_fork_over_window"
    assert (f" outcome=failed trigger=person start=not_started start_case={case} no_cold=no_sealed_boundary "
            in _end_line(caplog, claimed.fork_id))
