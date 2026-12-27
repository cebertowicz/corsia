"""A result with no room left is answered in short, so the checkpoint is still written (#5431)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from core.checkpoint_fork_kind import CHECKPOINT_KIND

from native_checkpoint_fixtures import seed_vendor_checkpoint_thread
from test_checkpoint_external_adapters import (
    _boundary, _request, _target, default_home, default_receipt,
)

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login
DISCOVERED_MODELS = {"claude-code": ("catalog-claude-code",), "codex": ("catalog-codex",)}

WINDOW = 262_144
#: What a cold fit may fill: the window less the 16,384 output tokens and its 1/20 framing margin.
COLD_FILL = WINDOW - 16_384 - WINDOW // 20
ENTRIES = 56


def _seed_long_continuity(harness: str) -> None:
    """A running checkpoint on a thread whose active entries list at about 226,000 characters."""
    from infra.continuity_store import add_entry
    from infra.database import get_db

    db = get_db()
    try:
        db.execute("UPDATE threads SET history_epoch=0, next_message_seq=2 WHERE id='thread-1'")
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('m1','thread-1','user','request','t0',1)"
        )
        for index in range(ENTRIES):
            add_entry(
                db, thread_id="thread-1", history_epoch=0, field="facts",
                body={"statement": f"Entry {index}: " + "kept state " * 350, "source_refs": []},
            )
        db.commit()
    finally:
        db.close()

    from core.checkpoint_types import CheckpointRequest
    from infra.checkpoints import create_running

    create_running(CheckpointRequest(
        id="checkpoint-1", thread_id="thread-1", history_epoch=0, previous_generation_id=None,
        through_seq=1, through_message_id="m1", trigger="pressure", mode="cold",
        source_harness=harness, source_model=f"catalog-{harness}",
        writer_harness=harness, writer_model=f"catalog-{harness}",
        originating_turn_id=None, first_included_seq=1, started_at="t1",
    ))


def _writer(reply_path) -> str:
    """A stand-in Claude: list every entry, wait for that call's reply, then write the checkpoint."""
    def call(message_id, content, used, stop):
        return json.dumps({"type": "assistant", "message": {
            "id": message_id, "stop_reason": stop, "content": content,
            "usage": {"input_tokens": used, "output_tokens": 50,
                      "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        }})

    listing = call("first", [{
        "type": "tool_use", "id": "list", "name": "mcp__corsia__continuity_edit",
        "input": {"operation": "inspect"},
    }], COLD_FILL, "tool_use")
    body = call("second", [{"type": "text", "text": "The whole checkpoint."}], COLD_FILL + 200, "end_turn")
    done = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                       "result": "The whole checkpoint."})
    return (
        "import os,sys,time\n"
        "sys.stdin.buffer.read()\n"
        f"print({listing!r}, flush=True)\n"
        f"while not os.path.exists({str(reply_path)!r}): time.sleep(0.02)\n"
        f"print({body!r}, flush=True)\n"
        f"print({done!r}, flush=True)\n"
    )


def _registry():
    from tools.continuity import ContinuityEditTool
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(ContinuityEditTool(registry))
    return registry


def _active_entries() -> int:
    from infra.database import get_db

    db = get_db()
    try:
        return db.execute(
            "SELECT COUNT(*) FROM continuity_entries WHERE thread_id='thread-1' AND state='active'"
        ).fetchone()[0]
    finally:
        db.close()


def _assert_held(reply: str) -> None:
    assert reply.startswith("Error: this result (")
    assert reply.endswith("over the remaining checkpoint room and was not sent; write the checkpoint now.")
    assert _active_entries() == ENTRIES  # Holding the listing back drops nothing saved.


def _claude_warm_source(tmp_path):
    from core.fork_cc import CCWarmSource
    from subagents.cc_invocation import ClaudeInvocation

    transcript = tmp_path / "source.jsonl"
    transcript.write_text('{"type":"user"}\n')
    return CCWarmSource(
        "thread-1", _boundary(), "source-session", str(transcript), transcript.stat().st_size,
        hashlib.sha256(transcript.read_bytes()).hexdigest(),
        ClaudeInvocation(
            binary="unused", permission_mode="bypassPermissions", session_id="source-session",
            working_dir=str(tmp_path), model="sonnet", effort="high",
        ),
        default_home("claude-code"), vendor_account_receipt=default_receipt("claude-code"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
async def test_claude_checkpoint_completes_when_the_writer_lists_more_than_fits(
    isolated_db, monkeypatch, tmp_path, warm,
):
    from core import fork_cc, fork_cc_bridge
    from core.fork_runtime import running_fork

    seed_vendor_checkpoint_thread([_target("claude-code")])
    _seed_long_continuity("claude-code")
    reply_path = tmp_path / "answered"

    async def prepare(*_args):
        return b"Write a checkpoint."

    async def spawn(*_args, **_kwargs):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", _writer(reply_path), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )

    monkeypatch.setattr(f"core.fork_cc_cold.prepare_{'warm' if warm else 'cold'}_payload", prepare)
    monkeypatch.setattr(fork_cc, "_spawn_process", spawn)
    request = replace(
        _request(_target("claude-code"), _claude_warm_source(tmp_path) if warm else None, binary="unused"),
        working_dir=str(tmp_path), tool_registry=_registry(),
    )
    ready = asyncio.Event()

    async def bound(_executor):
        ready.set()

    checkpoint = asyncio.create_task(fork_cc.invoke_fork(
        request, asyncio.Event(), kind=CHECKPOINT_KIND, on_tool_executor=bound,
    ))
    try:
        await asyncio.wait_for(ready.wait(), 5)
        reply = str(await asyncio.wait_for(fork_cc_bridge.execute(
            running_fork("thread-1", "checkpoint-1"),
            {"name": "continuity_edit", "arguments": {"operation": "inspect"},
             "provider_tool_call_id": "list"},
        ), 10))
        reply_path.write_text("answered")
        result = await asyncio.wait_for(checkpoint, 10)
    finally:
        checkpoint.cancel()
        await asyncio.gather(checkpoint, return_exceptions=True)

    _assert_held(reply)
    assert result.raw_body.strip() == "The whole checkpoint."
    assert result.diagnostic is None


def _codex_warm_source(tmp_path, monkeypatch):
    from core.fork_codex import CodexWarmSource

    home = Path(default_home("codex"))
    monkeypatch.setattr("llm.codex_rollout_files.default_codex_sessions_root", lambda: home / "sessions")
    rollout = home / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir(parents=True, exist_ok=True)
    provider_id = "33333333-3333-4333-8333-333333333333"
    rollout.write_text(json.dumps({
        "type": "session_meta", "payload": {"id": provider_id, "cwd": str(tmp_path)},
    }) + "\n")
    return CodexWarmSource(
        "thread-1", _boundary(), provider_id, str(rollout), rollout.stat().st_size,
        hashlib.sha256(rollout.read_bytes()).hexdigest(), str(home / "sessions"), str(tmp_path),
        "high", vendor_account_receipt=default_receipt("codex"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
async def test_codex_checkpoint_completes_when_the_writer_lists_more_than_fits(
    isolated_db, monkeypatch, tmp_path, warm,
):
    """A stand-in Codex session whose one tool call runs through the real callback code."""
    from core import fork_codex
    from subagents.codex_dynamic_tools import execute_dynamic_tool, fork_reply_fits

    seed_vendor_checkpoint_thread([_target("codex")])
    _seed_long_continuity("codex")
    replies, stopped = [], []

    class Session:
        active_turn_id, corsia_turn_identity, catalog_model_id = "writer-turn", None, None

        def __init__(self, **kwargs):
            self.on_event, self.model = kwargs["on_event"], kwargs["model"]
            self.fork_tool_result_fits = kwargs["fork_tool_result_fits"]
            self.tool_registry, self.fork_id = kwargs["tool_registry"], kwargs["fork_id"]
            self.corsia_thread_id = kwargs["corsia_thread_id"]

        def _request_terminate(self):
            stopped.append(True)

        async def start(self):
            used = {"inputTokens": COLD_FILL, "cachedInputTokens": 0, "outputTokens": 50}
            assert await fork_reply_fits(self, None, {"last": used, "total": used})
            reply, _error = await execute_dynamic_tool(
                self, "continuity_edit", {"operation": "inspect"}, {"callId": "list"},
            )
            replies.append(reply)
            if reply is not None:
                await self.on_event({"kind": "assistant_text", "text": "The whole checkpoint."})
                await self.on_event({"kind": "result", "token_volume": None})
            return True

        async def terminate(self):
            pass

    monkeypatch.setattr("subagents.codex_app_server.CodexAppServerSession", Session)
    request = replace(
        _request(_target("codex"), _codex_warm_source(tmp_path, monkeypatch) if warm else None,
                 binary="unused"),
        working_dir=str(tmp_path), tool_registry=_registry(),
    )
    result = await asyncio.wait_for(
        fork_codex.invoke_fork(request, asyncio.Event(), kind=CHECKPOINT_KIND), 20,
    )

    [reply] = replies
    assert stopped == []
    assert reply["success"] is False
    [item] = reply["contentItems"]
    _assert_held(item["text"])
    assert result.raw_body.strip() == "The whole checkpoint."
    assert result.diagnostic is None


@pytest.mark.parametrize("harness", ["claude-code", "codex"])
def test_a_result_is_held_only_when_the_output_allowance_would_be_used(harness):
    from core.fork_tools import over_room_reply

    request = _request(_target(harness), None, binary="unused")
    room = WINDOW - request.max_output_tokens
    listing = "kept state " * 4000

    assert over_room_reply(CHECKPOINT_KIND, request, listing, room - 8000, 8000) is None
    held = over_room_reply(CHECKPOINT_KIND, request, listing, room - 7999, 8000)
    assert held == (
        f"Error: this result ({len(listing)} characters) is 1 tokens over the remaining checkpoint "
        "room and was not sent; write the checkpoint now."
    )
    # A short confirmation is sent even inside the allowance: holding it back would free nothing.
    assert over_room_reply(CHECKPOINT_KIND, request, "Staged.", room + 100, 8) is None


@pytest.mark.parametrize("kind_path", [
    "core.artifact_review_fork_kind.ARTIFACT_REVIEW_KIND",
    "core.comment_side_run_kind.COMMENT_SIDE_RUN_KIND",
])
def test_a_fork_that_comments_still_sees_that_its_comment_was_saved(kind_path):
    """Told only that the result was not sent, it could post the same comment twice."""
    import importlib
    from functools import partial

    from core.fork_cc_context import CCForkContext
    from core.fork_codex_context import CodexForkContext
    from core.fork_tools import over_room_reply
    from subagents.codex_dynamic_tools import dynamic_tool_response

    module, name = kind_path.rsplit(".", 1)
    kind = getattr(importlib.import_module(module), name)
    saved = json.dumps({"comment": {"id": "c1", "body": "This date is wrong. " * 40}})
    # Inside the output allowance the reply is sent whole; past the window the fork is stopped.
    for used, fits in ((WINDOW - 8_000, True), (WINDOW - 10, False)):
        claude = CCForkContext(_target("claude-code"), used)
        assert claude.release_tool_result(saved, partial(
            over_room_reply, kind, _request(_target("claude-code"), None, binary="unused"),
        )) == (saved, fits)

        codex, reply = CodexForkContext(_target("codex"), used), dynamic_tool_response(saved)
        assert codex.release_tool_result(reply, partial(
            over_room_reply, kind, _request(_target("codex"), None, binary="unused"),
        )) is fits
        assert reply == dynamic_tool_response(saved)


def test_a_held_image_result_leaves_neither_its_picture_nor_its_size_behind():
    from functools import partial
    from types import SimpleNamespace

    from core.fork_cc_context import CCForkContext
    from core.fork_codex_context import CodexForkContext
    from core.fork_tools import over_room_reply

    class Picture(str):
        media = SimpleNamespace(image="data")

    used = WINDOW - 16_384
    claude = CCForkContext(_target("claude-code"), used)
    sent, fits = claude.release_tool_result(
        Picture("a chart"), partial(over_room_reply, CHECKPOINT_KIND,
                                    _request(_target("claude-code"), None, binary="unused")),
    )
    assert fits and sent.startswith("Error: this result (7 characters) is ")
    assert getattr(sent, "media", None) is None

    codex = CodexForkContext(_target("codex"), used)
    reply = {"success": True, "contentItems": [
        {"type": "inputText", "text": "a chart"}, {"type": "inputImage", "imageUrl": "data"},
    ]}
    assert codex.release_tool_result(reply, partial(
        over_room_reply, CHECKPOINT_KIND, _request(_target("codex"), None, binary="unused"),
    ))
    assert reply["success"] is False
    assert [item["type"] for item in reply["contentItems"]] == ["inputText"]
    assert 0 < claude.tokens - used < 100 and 0 < codex.tokens - used < 100
