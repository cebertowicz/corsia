"""A page side run starts warm on the agent's cached prefix only while that cache is likely live; else cold."""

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
    return _Request(FORK, "owner", _target(harness), "Answer the comments on Design.",
                    SimpleNamespace(projection=SimpleNamespace(sealed_boundary=BOUNDARY)))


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
    """The capture and the fork launch, recorded instead of run."""
    from core import fork_render, fork_runtime

    seen = SimpleNamespace(captures=[], invoked=[], source=SimpleNamespace(invocation=SimpleNamespace(
        mcp_config="/tools.json")), raises=[])

    async def capture(thread_id, boundary, **kwargs):
        seen.captures.append((thread_id, boundary, kwargs["target"].harness))
        return seen.source

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        seen.invoked.append(request)
        if seen.raises:
            raise seen.raises.pop(0)
        return SimpleNamespace(raw_body="done")

    monkeypatch.setattr(fork_render, "capture_warm_fork_source", capture)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    return seen


def _invoke(request):
    from core import comment_side_run_runtime as runtime

    return asyncio.run(runtime._invoke(FORK, request, asyncio.Event()))


@pytest.mark.parametrize("harness_name", ["claude-code", "codex"])
def test_a_side_run_starts_warm_when_the_agent_is_between_turns_inside_the_cache_life(
        owner, harness, harness_name, caplog):
    from core import comment_side_run_runtime as runtime

    _turn(owner, "earlier", ended_seconds_ago=3600)
    _turn(owner, "last", ended_seconds_ago=30)
    cold = _cold(harness_name)

    _invoke(cold)

    assert harness.captures == [("owner", BOUNDARY, harness_name)]
    (request,) = harness.invoked
    # The warm start is the cold request with the agent's own source added and nothing else changed:
    # the side run's instruction is the only new input after the agent's prefix.
    assert request.warm_source is harness.source
    assert replace(request, warm_source=None) == cold
    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        runtime._log_end(owner, FORK, "clean")
    assert f"comment side run end fork_id={FORK} outcome=clean trigger=agent start=warm " in caplog.text


@pytest.mark.parametrize("harness_name", ["claude-code", "codex"])
def test_a_side_run_starts_cold_while_the_agent_has_a_running_turn(owner, harness, harness_name):
    from core import comment_side_run_runtime as runtime

    _turn(owner, "last", ended_seconds_ago=30)
    _turn(owner, "now", running=True)
    cold = _cold(harness_name)

    _invoke(cold)

    assert harness.captures == []
    assert harness.invoked == [cold] and harness.invoked[0] is cold
    assert runtime._start_mode[FORK] == "cold"


@pytest.mark.parametrize("ended", [None, 241, 3600])
def test_a_side_run_starts_cold_once_the_agent_s_last_turn_is_past_the_cache_life(owner, harness, ended):
    from infra.checkpoint_admission import IDLE_WARM_DELAY_SECONDS

    assert IDLE_WARM_DELAY_SECONDS == 240
    if ended is not None:
        _turn(owner, "last", ended_seconds_ago=ended)
    cold = _cold("claude-code")

    _invoke(cold)

    assert harness.captures == []
    assert harness.invoked[0] is cold


def test_a_native_side_run_starts_cold_because_its_prefix_cannot_be_captured(owner, monkeypatch):
    from core import comment_side_run_runtime as runtime
    from core import fork_render, fork_runtime

    invoked, refused = [], []

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        invoked.append(request)

    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    monkeypatch.setattr(fork_render, "warm_capture_refused", lambda *args: refused.append(args))
    _turn(owner, "last", ended_seconds_ago=30)
    cold = _cold("native")

    _invoke(cold)

    assert refused == [("owner", "native", "native_source_unsupported")]
    assert invoked[0] is cold and runtime._start_mode[FORK] == "cold"


def test_a_warm_start_that_does_not_fit_runs_cold_once_before_any_write(owner, harness):
    from core import comment_side_run_runtime as runtime
    from core.fork_types import WarmForkUnusable

    _turn(owner, "last", ended_seconds_ago=30)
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

    _turn(owner, "last", ended_seconds_ago=30)
    runtime._steps[FORK] = Counter({"doc_comment_create": 1})
    harness.raises = [WarmForkUnusable("context truncated mid-run")]

    with pytest.raises(WarmForkUnusable):
        _invoke(_cold("claude-code"))

    assert len(harness.invoked) == 1


def test_the_warm_prefix_a_side_run_launches_is_byte_identical_while_the_agent_keeps_writing(
        owner, monkeypatch, tmp_path):
    """The Claude Code prefix is frozen with its digest at capture and re-read at launch: the agent's
    later turns append after the cut and don't change it, and a changed prefix is never launched."""
    from core import fork_cc, fork_render, fork_runtime

    transcript = tmp_path / "session.jsonl"
    prefix = b'{"type":"user","n":1}\n{"type":"assistant","n":2}\n'
    transcript.write_bytes(prefix)
    source = fork_cc.CCWarmSource(
        "owner", BOUNDARY, "session", str(transcript), len(prefix), hashlib.sha256(prefix).hexdigest(),
        SimpleNamespace(mcp_config="/tools.json"), None,
    )
    launched = []

    async def capture(*_args, **_kwargs):
        return source

    async def invoke(request, cancel_event, *, kind, **_kwargs):
        with transcript.open("ab") as stream:  # the agent's next turn, written after the capture
            stream.write(b'{"type":"user","n":3}\n')
        _snapshot_id, snapshot = fork_cc._snapshot(request.warm_source)
        launched.append((request, snapshot.read_bytes()))
        return SimpleNamespace(raw_body="done")

    monkeypatch.setattr(fork_render, "capture_warm_fork_source", capture)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    _turn(owner, "last", ended_seconds_ago=30)
    cold = _cold("claude-code")

    _invoke(cold)

    ((request, launched_prefix),) = launched
    assert launched_prefix == prefix
    assert request.instruction == cold.instruction
    transcript.write_bytes(b'{"type":"user","n":9}\n{"type":"assistant","n":2}\n')
    with pytest.raises(RuntimeError, match="prefix changed"):
        fork_cc._snapshot(source)
