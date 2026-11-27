"""Boot-time E2E mock mode with deterministic LLM responses."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from fastapi import APIRouter, HTTPException
from loguru import logger

import e2e_mock_calls as mock_calls
import e2e_pressure_fixture as pressure_fixture
from e2e_mock_responses import _make_chunk, _make_non_streaming, _stream_tool_calls

_mock_replies: list[dict] = []
_mock_gates: dict[str, asyncio.Event] = {}
_call_count: int = 0
_consumed_targeted_replies: set[int] = set()
_last_targeted_replies: dict[bool, dict] = {}
_last_thread_replies: dict[str, dict] = {}
_delivery_delay: float = 0.0
_prepare_batch_original: Any = None

_DEFAULT_REPLY: dict = {
    "role": "assistant",
    "content": "This is a test response.",
    "finish_reason": "stop",
}


def _reset_mock_state(replies: list[dict] | None = None) -> None:
    """Replace the mock response queue and its response, content and completion gates."""
    global _mock_replies, _mock_gates, _call_count
    global _consumed_targeted_replies, _last_targeted_replies, _last_thread_replies
    for event in _mock_gates.values():
        event.set()
    _mock_replies = replies or []
    _mock_gates = {
        gate_name: asyncio.Event()
        for reply in _mock_replies for key in ("response_gate", "content_gate", "completion_gate")
        if isinstance((gate_name := reply.get(key)), str) and gate_name
    }
    _call_count = 0
    _consumed_targeted_replies = set()
    _last_targeted_replies = {}
    _last_thread_replies = {}
    mock_calls.reset()
    if _prepare_batch_original is not None:
        _set_delivery_delay(0.0)


def _thread_reply(thread_id: str) -> dict:
    """Serve the calling thread's own seeded replies in order, then repeat its last."""
    for index, reply in enumerate(_mock_replies):
        if index in _consumed_targeted_replies or reply.get("match_thread") != thread_id:
            continue
        _consumed_targeted_replies.add(index)
        _last_thread_replies[thread_id] = reply
        return reply
    return _last_thread_replies.get(thread_id, _DEFAULT_REPLY.copy())


def _next_reply(*, stream: bool | None = None) -> dict:
    """Return the reply for this call shape, preserving legacy FIFO by default.

    A queue whose replies carry ``match_thread`` serves only those threads: a call
    from any other thread gets the default reply and is not counted, but it is
    logged at WARNING and listed by ``GET /api/test/mock-responses``.
    """
    global _call_count
    targeted_threads = {reply["match_thread"] for reply in _mock_replies if "match_thread" in reply}
    if targeted_threads:
        thread_id = mock_calls.calling_thread_id()
        if thread_id is None or thread_id not in targeted_threads:
            mock_calls.record(thread_id, stream)
            return _DEFAULT_REPLY.copy()
        _call_count += 1
        return _thread_reply(thread_id)

    call_index = _call_count
    _call_count += 1
    if not _mock_replies:
        return _DEFAULT_REPLY.copy()

    targeted = stream is not None and any(
        "match_stream" in reply for reply in _mock_replies
    )
    if targeted:
        assert stream is not None
        stream_key: bool = stream
        for index, reply in enumerate(_mock_replies):
            if index in _consumed_targeted_replies:
                continue
            if reply.get("match_stream") is stream_key:
                _consumed_targeted_replies.add(index)
                _last_targeted_replies[stream_key] = reply
                return reply
        for index, reply in enumerate(_mock_replies):
            if index in _consumed_targeted_replies or "match_stream" in reply:
                continue
            _consumed_targeted_replies.add(index)
            _last_targeted_replies[stream_key] = reply
            return reply
        return _last_targeted_replies.get(stream_key, _DEFAULT_REPLY.copy())

    idx = min(call_index, len(_mock_replies) - 1)
    return _mock_replies[idx]


def _release_mock_gate(gate_name: str) -> bool:
    event = _mock_gates.get(gate_name)
    if event is None:
        return False
    event.set()
    return True


async def _wait_for_gate(reply: dict, key: str) -> None:
    gate_name = reply.get(key)
    if gate_name is None:
        return
    if not isinstance(gate_name, str) or not gate_name:
        raise ValueError(f"{key} must be a non-empty string")
    event = _mock_gates.get(gate_name)
    if event is None:
        raise RuntimeError(f"Mock {key} {gate_name!r} was not seeded")
    await event.wait()


async def _streaming_iter(reply: dict):
    """Yield litellm-style streaming chunks with optional delayed completion."""
    delay_ms = reply.get("delay_ms", 0) or 0
    reasoning = reply.get("reasoning_content")

    if delay_ms > 0 and not reasoning:
        await asyncio.sleep(delay_ms / 1000.0)

    if reasoning:
        mid = len(reasoning) // 2
        yield _make_chunk(reasoning_content=reasoning[:mid] or reasoning)
        if mid > 0:
            yield _make_chunk(reasoning_content=reasoning[mid:])
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000.0)

    await _wait_for_gate(reply, "completion_gate")

    content = reply.get("content")
    if content:
        mid = len(content) // 2
        yield _make_chunk(content=content[:mid] or content)
        # A content gate holds the reply half-written, as a slow model leaves it mid-stream.
        await _wait_for_gate(reply, "content_gate")
        if mid > 0:
            yield _make_chunk(content=content[mid:])

    async for chunk in _stream_tool_calls(reply):
        yield chunk

    yield _make_chunk(finish_reason=reply.get("finish_reason", "stop"))


async def _mock_acompletion(**kwargs: Any) -> Any:
    """Drop-in replacement for ``llm.base.acompletion``."""
    reply = _next_reply(stream=bool(kwargs.get("stream")))
    await _wait_for_gate(reply, "response_gate")
    if reply.get("raise"):  # a provider call that fails outright, with this text
        raise RuntimeError(str(reply["raise"]))
    if kwargs.get("stream"):
        return _streaming_iter(reply)
    delay_ms = reply.get("delay_ms", 0) or 0
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)
    await _wait_for_gate(reply, "completion_gate")
    return _make_non_streaming(reply)


async def _skip_harness_discovery() -> list:
    """Keep mock E2E startup from probing ambient subscription CLIs."""
    return []


@contextmanager
def mock_engine():
    """Patch completion and model availability within the E2E lifespan."""
    from llm import model_status

    production_active_providers = model_status._cloud_providers_active
    with (
        patch("llm.base.acompletion", new=_mock_acompletion),
        patch("app_lifecycle._startup_harness_discovery", new=_skip_harness_discovery),
        patch.object(
            model_status,
            "_cloud_providers_active",
            new=lambda: production_active_providers() | {"mock"},
        ),
    ):
        logger.warning(
            "\n"
            "╔══════════════════════════════════════════════════════════════╗\n"
            "║  ⚠️  MOCK MODE ACTIVE                                      ║\n"
            "║  All LLM responses are seeded mocks.                       ║\n"
            "║  DB = ephemeral E2E mock DB  |  uploads = uploads-e2e-mock ║\n"
            "╚══════════════════════════════════════════════════════════════╝"
        )
        yield


router = APIRouter(prefix="/api/test", tags=["test"])


@router.post("/closed-email-draft")
def seed_closed_email_draft(body: dict) -> dict:
    """Seed a real email draft for the removal race E2E."""
    from pathlib import Path
    from infra import config
    from tools.action_drafts import create_draft
    from tools.reviewed_drafts import working_root

    workspace = Path(config.WORKSPACE).resolve()
    path = Path(body["path"]).resolve()
    root = working_root(body["thread_id"]).resolve()
    relative = path.relative_to(workspace)
    root.mkdir(parents=True, exist_ok=True)
    attachments = []
    for item in body["attachments"]:
        source = Path(item["path"]).resolve()
        source.relative_to(workspace)
        target = root / source.name
        if source.is_file() and not item.get("unavailable"):
            target.write_bytes(source.read_bytes())
        attachments.append({"name": item["name"], "path": target.name, "size": item["size"]})
    draft = create_draft(body["thread_id"], "email", str(relative), path.read_bytes(), {"attachments": attachments})
    return {"draft_id": draft["draft_id"]}


@router.post("/settle-email-draft")
def settle_email_draft(body: dict) -> dict:
    """Settle a disposable draft through the same state writers used by delivery."""
    from tools.action_drafts import claim_for_send, discard_draft, mark_sent

    draft_id = body["draft_id"]
    if body["state"] == "sent":
        claim_for_send(draft_id)
        mark_sent(draft_id, "e2e-provider-accepted")
    elif body["state"] == "discarded":
        discard_draft(draft_id)
    else:
        raise HTTPException(400, "Unsupported draft state")
    return {"state": body["state"]}


router.include_router(pressure_fixture.router)


async def _require_owned_thread(token: str, thread_id: str) -> None:
    """Any valid token must not be able to reach another user's session."""
    from infra.auth import authenticate
    from infra.database import get_db
    from infra.db_async import run_in_db

    user = authenticate(token)
    if not user:
        raise HTTPException(401)

    def _owned():
        db = get_db()
        try:
            return db.execute(
                "SELECT id FROM threads WHERE id = ? AND user_id = ?",
                (thread_id, user["id"]),
            ).fetchone() is not None
        finally:
            db.close()

    if not await run_in_db(_owned):
        raise HTTPException(404, "Thread not found")


@router.post("/inject-message")
async def inject_message(token: str, body: dict) -> dict:
    """Inject a pre-built message row directly into a session for E2E testing."""
    import uuid
    from infra.database import write_transaction
    from infra.db_async import run_in_db
    from infra.queries import insert_message
    from infra.time import utc_now_iso
    from infra import state

    thread_id = body.get("thread_id") or ""
    msg = body.get("message") or {}
    if not thread_id or not msg:
        raise HTTPException(400, "thread_id and message are required")
    await _require_owned_thread(token, thread_id)

    mid = str(uuid.uuid4())
    now = utc_now_iso()
    role = msg.get("role", "system")
    content = msg.get("content", "")
    metadata = msg.get("metadata")
    if role in ("assistant", "tool") and not {"turn_id", "turn_unbound_reason"} & (metadata or {}).keys():
        metadata = {**(metadata or {}), "turn_unbound_reason": "legacy_import"}  # fixtures have no live Turn
    def _write():
        with write_transaction(None, scope="e2e_mock_message") as db:
            insert_message(thread_id, role, content,
                           metadata if metadata is not None else None,
                           msg_id=mid, db=db, created_at=now)

    await run_in_db(_write)
    state.broadcast_to_thread(thread_id, {
        "type": "message_added",
        "thread_id": thread_id,
        "message": {"id": mid, "role": role, "content": content,
                    "metadata": metadata, "created_at": now},
    })
    return {"ok": True, "message_id": mid}


@router.post("/fail-queued-input")
async def fail_queued_input(token: str, body: dict) -> dict:
    """End one queued input no Turn has claimed as failed, through the writer a fail-closed admission uses.

    The row is left as production leaves it: failed with its reason, visible and retryable, broadcast to
    the thread, and its failure reported to its owner.
    """
    from infra.database import write_transaction
    from infra.db_async import run_in_db
    from infra.failed_wake_surface import drive_failed_wake_owners
    from infra.queued_input_settlement import fail_queued
    from infra.send_broadcast import broadcast_message_rows

    thread_id = body.get("thread_id") or ""
    message_id = body.get("message_id") or ""
    error = body.get("error") or ""
    if not thread_id or not message_id or not error:
        raise HTTPException(400, "thread_id, message_id and error are required")
    await _require_owned_thread(token, thread_id)

    def _fail() -> tuple[str, ...]:
        with write_transaction(None, scope="e2e_mock_fail_queued") as db:
            row = db.execute(
                "SELECT id,delivery_revision FROM messages WHERE id=? AND thread_id=? "
                "AND delivery_state='queued' AND active_turn_id IS NULL",
                (message_id, thread_id),
            ).fetchone()
            return fail_queued(db, thread_id, [row], error=error) if row is not None else ()

    failed = await run_in_db(_fail)
    if not failed:
        raise HTTPException(409, "The input is not queued, or a Turn has claimed it")
    await broadcast_message_rows(thread_id, failed)
    await drive_failed_wake_owners(failed)
    return {"ok": True, "message_ids": list(failed)}


@router.post("/mock-gates/{gate_name}/release")
async def release_mock_gate(gate_name: str) -> dict:
    """Release one response or completion gate seeded for the current E2E mock queue."""
    if not _release_mock_gate(gate_name):
        raise HTTPException(404, f"Unknown mock gate: {gate_name}")
    return {"ok": True, "gate": gate_name}


def _set_delivery_delay(seconds: float) -> None:
    """Slow the step between an input's admission and its provider start, as a slow start does."""
    global _delivery_delay, _prepare_batch_original
    import infra.thread_execution as thread_execution

    _delivery_delay = seconds
    if _prepare_batch_original is not None:
        return
    _prepare_batch_original = thread_execution._prepare_batch

    async def delayed(batch, **kwargs):
        if _delivery_delay > 0:
            await asyncio.sleep(_delivery_delay)
        return await _prepare_batch_original(batch, **kwargs)

    thread_execution._prepare_batch = delayed


@router.post("/mock-delivery-delay")
async def set_mock_delivery_delay(body: dict) -> dict:
    """Delay every later input's delivery by ``seconds`` after it is stored; 0 clears it.

    ``response_gate`` holds the model's reply, not the send that precedes it, so it cannot
    show what a slow start does to a request that waits for it.
    """
    seconds = body.get("seconds", 0)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 30:
        raise HTTPException(400, "seconds must be a number from 0 to 30")
    _set_delivery_delay(float(seconds))
    return {"ok": True, "seconds": float(seconds)}


@router.get("/mock-gates/{gate_name}/wait")
async def wait_for_mock_gate(gate_name: str) -> dict:
    """Let an isolated fixture process await the same deterministic gate."""
    event = _mock_gates.get(gate_name)
    if event is None:
        raise HTTPException(404, f"Unknown mock gate: {gate_name}")
    await event.wait()
    return {"ok": True, "gate": gate_name}


@router.get("/harness-responses/{harness}/next")
async def next_harness_response(harness: str) -> dict:
    """Serve one seeded reply to a network-confined CLI fixture process."""
    if harness not in {"claude-code", "codex"}:
        raise HTTPException(404, f"Unknown fixture harness: {harness}")
    return {"reply": _next_reply(stream=True)}


@router.get("/mock-responses")
async def read_mock_response_state() -> dict:
    """Expose deterministic call count for no-retry-loop E2E assertions, and the calls no seeded reply served."""
    return {"call_count": _call_count, "unmatched_calls": mock_calls.unmatched}


@router.post("/mock-responses")
async def seed_mock_responses(body: dict) -> dict:
    """Seed mock LLM responses for E2E tests.

    Body: ``{"replies": [{"content": "...", "reasoning_content": "...", ...}]}``

    ``response_gate`` holds a call before it responds, ``completion_gate`` after
    its reasoning, until ``/mock-gates/{name}/release``. ``match_thread`` binds a
    reply to one native thread's turns. A seed replaces queue and gates.
    """
    replies = body.get("replies", [])
    _reset_mock_state(replies)
    return {"ok": True, "queued": len(replies)}
