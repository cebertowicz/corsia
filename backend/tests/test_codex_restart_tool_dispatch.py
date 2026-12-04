"""First tool calls after a real backend restart retain exact execution owners."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from tests.contract.matrix_backend import IsolatedBackend
from tests.contract.matrix_runner import (
    BackendClient, TurnDriver, assistant_texts, checked_send_frames, frame_types,
)


def _write_scoped_receipt_budget_sitecustomize(
    tmp_path, *, stale_call_ids, delay_call_id=None, delay_seconds=0.0,
):
    """A sitecustomize.py giving only ``stale_call_ids`` the short budget.

    Optionally also delays when a different call's receipt becomes visible
    (``delay_call_id``), to prove that call still keeps the full budget.
    """
    startup = tmp_path / "startup"
    startup.mkdir(exist_ok=True)
    lines = [
        "import os",
        "import sys",
        "sys.path.insert(0, os.getcwd())",
        "from tests.contract.receipt_budget_scope import install_scoped_receipt_budget",
        f"install_scoped_receipt_budget({sorted(stale_call_ids)!r})",
    ]
    if delay_call_id:
        lines += [
            "import time",
            "from subagents.codex_durable_receipts import RolloutReceiptCursor",
            "_original_read_receipt = RolloutReceiptCursor.read_receipt",
            "_delay_start = {}",
            "def _delayed_read_receipt(self, turn_id, call_id):",
            f"    if call_id == {delay_call_id!r}:",
            "        start = _delay_start.setdefault(call_id, time.monotonic())",
            f"        if time.monotonic() - start < {delay_seconds!r}:",
            "            return None",
            "    return _original_read_receipt(self, turn_id, call_id)",
            "RolloutReceiptCursor.read_receipt = _delayed_read_receipt",
        ]
    (startup / "sitecustomize.py").write_text("\n".join(lines) + "\n")
    return startup


async def _send(client, thread_id, content):
    async with TurnDriver(client.backend) as driver:
        await driver.subscribe(thread_id)
        input_id = await driver.send(thread_id, content)
        frames, turn_id = await driver.collect_send(thread_id, input_id, timeout=15)
    return checked_send_frames(frames, turn_id, input_id)


async def _read_probe(client, thread_id, call_id):
    await client.seed_replies([
        {"tool_calls": [{"id": call_id, "name": "read_file",
                         "arguments_json": json.dumps({"path": "restart-probe.txt"})}],
         "finish_reason": "tool_calls"},
        {"content": "PROBE_COMPLETE", "finish_reason": "stop"},
    ])
    frames = await _send(client, thread_id, "Read restart-probe.txt")
    done = [frame for frame in frames if frame.get("type") == "tool_done"]
    diagnostics = [(frame.get("type"), frame.get("turn_id")) for frame in frames]
    assert len(done) == 1, diagnostics
    assert "restart dispatcher payload" in str(done[0].get("result")), diagnostics
    assert "PROBE_COMPLETE" in assistant_texts(frames), diagnostics
    return done[0]["turn_id"]


async def _fail_on_stale_receipt(client, backend, thread_id):
    """A write whose receipt never matches fails visibly, and one wake answers the person."""
    await client.seed_replies([{
        "tool_calls": [{
            "id": "current-call", "receipt_call_id": "stale-call",
            "name": "write_file", "arguments": {
                "path": "must-not-exist.txt", "content": "unexpected effect",
            },
        }], "finish_reason": "tool_calls",
    }, {"content": "WAKE_ANSWERED", "finish_reason": "stop"}])
    async with TurnDriver(backend) as driver:
        await driver.subscribe(thread_id)
        frames = await driver.send_and_collect(thread_id, "Write the test file", timeout=15)
    assert "turn_complete" in frame_types(frames) or "error" in frame_types(frames), frames
    rows = await client.messages(thread_id)
    assert any(
        "Timed out waiting for the current Codex tool usage receipt after 0.1s"
        in str(row.get("content", "")) for row in rows
    ), rows
    # The failed Turn never answered the person, so one wake answers it once
    # (the mock's second reply; an exhausted queue would repeat the tool call).
    for _ in range(150):
        if await client.active_turn_count(thread_id) == 0:
            break
        await asyncio.sleep(0.1)
    assert await client.active_turn_count(thread_id) == 0, backend.log_tail(60)
    rows = await client.messages(thread_id)
    assert sum(
        (row.get("metadata") or {}).get("event_type") == "system.turn.unanswered_input"
        for row in rows
    ) == 1, rows
    assert any(
        row.get("role") == "assistant" and "WAKE_ANSWERED" in str(row.get("content") or "")
        for row in rows
    ), rows
    assert not list(backend.workspace.rglob("must-not-exist.txt"))


@pytest.mark.asyncio
async def test_send_collection_waits_for_input_turn_and_rejects_empty_reply():
    class Socket:
        def __init__(self, frames):
            self.frames = iter(frames)

        async def recv(self):
            return json.dumps(next(self.frames))

    stream = [
        {"type": "input_queued", "input_id": "input", "message_id": "message"},
        {"type": "turn_complete", "turn_id": "foreign"},
        {"type": "message_added", "message": {"id": "message", "active_turn_id": "own"}},
        {"type": "step_text", "turn_id": "own", "content": "answer"},
        {"type": "turn_complete", "turn_id": "own"},
    ]
    driver = TurnDriver.__new__(TurnDriver)
    driver.frames = []
    driver._ws = Socket(stream)
    old = await driver.collect("thread", until=("turn_complete", "error"), timeout=1)
    assert old[-1]["turn_id"] == "foreign"
    assert not assistant_texts(old)

    driver.frames = []
    driver._ws = Socket(stream)
    frames, turn_id = await driver.collect_send("thread", "input", timeout=1)
    assert turn_id == "own"
    assert assistant_texts(checked_send_frames(frames, turn_id, "input")) == ["answer"]
    assert [f.get("turn_id") for f in frames if f["type"] == "turn_complete"] == ["foreign", "own"]

    empty = [
        {"type": "step_text", "turn_id": "foreign", "content": "wrong turn"},
        {"type": "turn_complete", "turn_id": "own"},
    ]
    with pytest.raises(AssertionError, match=r"input turn='own'.*turn_complete.*own"):
        checked_send_frames(empty, "own", "input")
    errored = [{"type": "message_added", "message": {
        "role": "assistant", "content": "provider failed", "metadata": {"error": True}}}]
    with pytest.raises(AssertionError, match=r"added=.*'assistant', 'provider failed', \['error'\]"):
        checked_send_frames(errored + empty[1:], "own", "input")
    with pytest.raises(AssertionError):
        checked_send_frames(frames + [{"type": "error"}], turn_id, "input")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["input_error", "anonymous_error", "accepted_error", "closed", "foreign"])
async def test_send_and_collect_preserves_failures_and_excludes_foreign_turns(case):
    class Socket:
        async def send(self, raw):
            input_id = json.loads(raw)["input_id"]
            streams = {
                "input_error": [{"type": "error", "input_id": input_id}],
                "anonymous_error": [{"type": "error", "detail": "unavailable"}],
                "accepted_error": [
                    {"type": "input_accepted", "input_id": input_id, "turn_id": "own"},
                    {"type": "error", "detail": "unavailable"},
                ],
                "closed": [],
                "foreign": [
                    {"type": "turn_complete", "turn_id": "foreign"},
                    {"type": "input_accepted", "input_id": input_id, "turn_id": "own"},
                    {"type": "error", "turn_id": "foreign"},
                    {"type": "step_text", "turn_id": "own", "content": "answer"},
                    {"type": "turn_complete", "turn_id": "own"},
                ],
            }
            self.frames = iter(streams[case])

        async def recv(self):
            frame = next(self.frames, None)
            if frame is None:
                if case == "closed":
                    raise OSError("closed")
                await asyncio.Event().wait()
            return json.dumps(frame)

    driver = TurnDriver.__new__(TurnDriver)
    driver.frames = []
    driver._ws = Socket()
    frames = await asyncio.wait_for(driver.send_and_collect("thread", "hello", timeout=10), 1)
    if case == "closed":
        assert frame_types(frames) == ["__socket_closed__"]
    elif case == "accepted_error":
        assert frame_types(frames) == ["input_accepted", "error"]
    elif case == "foreign":
        assert frame_types(frames) == ["input_accepted", "step_text", "turn_complete"]
        assert assistant_texts(frames) == ["answer"]
        assert all(frame.get("turn_id") != "foreign" for frame in frames)
    else:
        assert frame_types(frames) == ["error"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_first_tools_in_existing_and_fresh_conversations_after_restart(tmp_path):
    """Exercise HTTP/WS, restart recovery, real registration, and the real tool registry."""
    backend = IsolatedBackend(tmp_path)
    await asyncio.to_thread(backend.boot)
    client = BackendClient(backend, "codex")
    (backend.workspace / "restart-probe.txt").write_text("restart dispatcher payload")
    try:
        existing = await client.create_session("existing restart conversation")
        before = await _read_probe(client, existing, "before-restart")
        await asyncio.to_thread(backend.stop)
        restart_log_offset = backend.log_path.stat().st_size
        await asyncio.to_thread(backend.boot)
        # Wait for this restart's discovery completion before sending (#3717).
        # The old receipt can otherwise be superseded during turn admission.
        # Match backend.boot's 90s readiness bound for this startup task.
        async with asyncio.timeout(90):
            while True:
                with backend.log_path.open("rb") as log:
                    log.seek(restart_log_offset)
                    startup_log = log.read().decode(errors="replace")
                if "harness model discovery startup failures:" in startup_log or (
                    "harness model discovery startup failed:" in startup_log
                ):
                    raise AssertionError(startup_log)
                if "harness model discovery startup:" in startup_log:
                    break
                assert backend.process.poll() is None, backend.log_tail(60)
                await asyncio.sleep(0.1)
        fresh = await client.create_session("fresh post-restart conversation")
        after = []
        for label, thread_id in (("existing", existing), ("fresh", fresh)):
            await client.seed_replies([{"content": "CHAT_WORKS", "finish_reason": "stop"}])
            frames = await _send(client, thread_id, "Say hello")
            assert "CHAT_WORKS" in assistant_texts(frames), [
                (frame.get("type"), frame.get("turn_id")) for frame in frames
            ]
            after.append(await _read_probe(client, thread_id, f"{label}-after-restart"))
            assert await client.active_turn_count(thread_id) == 0
        assert len(set([before, *after])) == 3
        # Inspect only this test process's disposable database, after all sends.
        with sqlite3.connect(backend.state / "corsia.db") as db:
            for thread_id, turn_id in zip((existing, fresh), after, strict=True):
                assert db.execute(
                    "SELECT status FROM active_turns WHERE id=? AND thread_id=?",
                    (turn_id, thread_id),
                ).fetchone() == ("completed",)
    finally:
        await asyncio.to_thread(backend.stop)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unmatched_tool_receipts_fail_visibly_after_restart(tmp_path, monkeypatch):
    """The real transport exit persists a failure and releases both conversations."""
    startup = _write_scoped_receipt_budget_sitecustomize(tmp_path, stale_call_ids={"current-call"})
    backend = IsolatedBackend(tmp_path)
    environment = backend._env
    monkeypatch.setattr(backend, "_env", lambda: environment() | {"PYTHONPATH": str(startup)})
    await asyncio.to_thread(backend.boot)
    client = BackendClient(backend, "codex")
    (backend.workspace / "restart-probe.txt").write_text("restart dispatcher payload")
    try:
        existing = await client.create_session("existing failure conversation")
        await _read_probe(client, existing, "seed")
        await asyncio.to_thread(backend.stop)
        await asyncio.to_thread(backend.boot)
        fresh = await client.create_session("fresh failure conversation")
        for thread_id in (existing, fresh):
            await _fail_on_stale_receipt(client, backend, thread_id)
            await _read_probe(client, thread_id, "after-failure")
    finally:
        await asyncio.to_thread(backend.stop)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_post_failure_probe_receipt_is_not_held_to_the_stale_budget(tmp_path, monkeypatch):
    """A genuinely delayed-but-real probe receipt must not inherit the
    stale call's short budget in the same backend process (#2720)."""
    startup = _write_scoped_receipt_budget_sitecustomize(
        tmp_path, stale_call_ids={"current-call"},
        delay_call_id="after-failure", delay_seconds=0.5,
    )
    backend = IsolatedBackend(tmp_path)
    environment = backend._env
    monkeypatch.setattr(backend, "_env", lambda: environment() | {"PYTHONPATH": str(startup)})
    await asyncio.to_thread(backend.boot)
    client = BackendClient(backend, "codex")
    (backend.workspace / "restart-probe.txt").write_text("restart dispatcher payload")
    try:
        existing = await client.create_session("existing failure conversation")
        await _read_probe(client, existing, "seed")
        await _fail_on_stale_receipt(client, backend, existing)
        # The probe's receipt only becomes visible after 0.5s -- above the
        # stale budget, comfortably below the product default -- and must
        # still succeed, in the SAME process, without a restart.
        await _read_probe(client, existing, "after-failure")
    finally:
        await asyncio.to_thread(backend.stop)
