"""Retry sends a message's files again, with or without words.

Each message goes through the real send, is marked ended, and is then retried
through the real Retry; only the call that starts a model is replaced.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from shared_send_fixtures import _insert_thread
from test_subagent_feed_files import (
    _FILES,
    _MODELS,
    _THREAD,
    _handed_text,
    _query,
    _register_uploads,
    _replace_model_start,
    _send,
)

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


async def _retry_ended_send(monkeypatch, kind: str, content: str, state: str):
    """Send two files, end that message as `state`, press Retry; return what started the model."""
    from api.thread_inbox_actions import retry_thread_delivery_now

    start = _replace_model_start(monkeypatch, kind)
    assert await _send(monkeypatch, content, [dict(item) for item in _FILES]) == []
    _query("UPDATE active_turns SET status='completed',ended_at='t1'")
    _query(f"UPDATE messages SET delivery_state='{state}' WHERE id='input'")
    start.reset_mock()
    if kind == "model":
        monkeypatch.setattr("infra.send_dispatch.dispatch_native_event", start, raising=False)
    user_id = _query(f"SELECT user_id FROM threads WHERE id='{_THREAD}'")[0]["user_id"]
    result = await retry_thread_delivery_now(_THREAD, "input", user_id)
    return start, result["revived_message_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
@pytest.mark.parametrize("state", ["failed", "ambiguous"])
@pytest.mark.parametrize("content", ["", "look at these"], ids=["files-only", "words-and-files"])
async def test_retry_hands_the_model_the_files_again(monkeypatch, tmp_path, kind, state, content):
    _register_uploads(tmp_path, monkeypatch)
    _insert_thread(_THREAD, model=_MODELS[kind])

    start, copy_id = await _retry_ended_send(monkeypatch, kind, content, state)

    row = _query(f"SELECT metadata,delivery_options FROM messages WHERE id='{copy_id}'")[0]
    for column in ("metadata", "delivery_options"):
        files = json.loads(row[column]).get("attachments") or []
        assert [item["file_id"] for item in files] == ["png-1", "pdf-1"], column
    start.assert_awaited_once()
    text = _handed_text(start, kind)
    assert content in text
    assert "[Image attached: shot.png]" in text
    assert "[Document attached: spec.pdf, saved at " in text
    assert len(start.call_args.kwargs["media_projection"].images) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("attachments", [None, []], ids=["no-list", "empty-list"])
@pytest.mark.parametrize("content", ["", "   "], ids=["empty", "spaces"])
async def test_the_send_refuses_a_message_with_no_words_files_or_comments(content, attachments):
    from infra.send_service import send_thread_input
    from infra.send_types import SendRejected

    _insert_thread(_THREAD, model=_MODELS["claude-code"])
    row = _query(f"SELECT * FROM threads WHERE id='{_THREAD}'")[0]

    with pytest.raises(SendRejected, match="Message content is empty"):
        await send_thread_input(
            _THREAD, row, content, input_id="input", native_mode="event", attachments=attachments,
        )

    assert _query("SELECT id FROM messages WHERE id='input'") == []
