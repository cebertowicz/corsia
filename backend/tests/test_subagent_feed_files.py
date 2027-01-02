"""A worker's chat takes files sent with no words, as the main chat does.

Each send goes from the WebSocket handler through the real ``send_thread_input``,
preflight and dispatch; only the call that starts a model is replaced.
"""
from __future__ import annotations

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from shared_send_fixtures import (
    _insert_native_model,
    _insert_thread,
    _install_fake_native_context_agent,
)
from test_attachment_saved_path_delivery import _accept
from test_reply_context import _comment
from vendor_account_fixtures import signed_in_default

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

_THREAD = "files-only-thread"
_USER = {"id": "u-test"}
_MODELS = {"claude-code": "claude-code/sonnet", "codex": "codex/gpt-5-codex", "model": "native/test"}
_PDF = {"file_id": "pdf-1", "filename": "spec.pdf", "mime_type": "application/pdf"}
_PNG = {
    "file_id": "png-1", "filename": "shot.png", "mime_type": "image/png",
    "url": "/api/uploads/u-test/png-1/shot.png",
}
_FILES = [_PNG, _PDF]


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (4, 4)).save(out, "PNG")
    return out.getvalue()


def _register_uploads(tmp_path, monkeypatch) -> None:
    from infra import config
    from registry import models as registry_models

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    for attachment, data in ((_PNG, _png()), (_PDF, b"x")):
        path = (
            tmp_path / ".threads" / _THREAD / "uploads"
            / attachment["file_id"] / attachment["filename"]
        )
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        registry_models.register_artifact(
            integration="upload", type="upload", external_id=attachment["file_id"],
            parent_thread_id=_THREAD, path=str(path),
        )


def _query(sql: str):
    from infra.database import get_db

    db = get_db()
    try:
        rows = db.execute(sql).fetchall()
        db.commit()
        return rows
    finally:
        db.close()


def _replace_model_start(monkeypatch, kind: str):
    """Let the kind's model take images, and return the mock that stands in for it."""
    if kind == "claude-code":
        from connections import models
        from subagents import cc_runtime

        monkeypatch.setattr(models, "connection_available", lambda _name: True)
        monkeypatch.setattr(cc_runtime, "is_live", lambda _thread_id: False)
        start = AsyncMock(side_effect=_accept)
        monkeypatch.setattr(cc_runtime, "feed", start)
        monkeypatch.setattr(cc_runtime, "feed_main", start)
    elif kind == "codex":
        from subagents import codex_runtime

        monkeypatch.setattr(codex_runtime, "has_thread_id", AsyncMock(return_value=True))
        monkeypatch.setattr(codex_runtime, "has_prior_messages", AsyncMock(return_value=True))
        start = AsyncMock(side_effect=_accept)
        monkeypatch.setattr(codex_runtime, "feed", start)
        monkeypatch.setattr(codex_runtime, "feed_main", start)
    else:
        async def accept(*args, **kwargs):
            return "turn_engine", None, await _accept(*args, **kwargs)

        _install_fake_native_context_agent(monkeypatch)
        _insert_native_model(_MODELS["model"])
        start = AsyncMock(side_effect=accept)
        monkeypatch.setattr("infra.send_dispatch.dispatch_native_delegation", start)

        async def accept_main(*args, **kwargs):
            return "turn_engine", await _accept(*args, **kwargs)

        main = AsyncMock(side_effect=accept_main)
        monkeypatch.setattr("infra.send_dispatch.dispatch_native_ws", main)
    _query(f"UPDATE models SET supports_vision=1 WHERE id='{_MODELS[kind]}'")
    if kind != "model":
        signed_in_default(kind)  # the account's model list repeats the catalog's capabilities
    return start


def _handed_text(start, kind: str) -> str:
    return start.call_args.args[2 if kind == "model" else 1]


async def _send(monkeypatch, content, attachments, reply_context=None):
    import ws as ws_module
    from infra import state

    events: list[dict] = []

    async def emit(_ws, payload):
        events.append(payload)

    monkeypatch.setattr(state, "send_to_client", emit)
    await ws_module._handle_subagent_feed(
        SimpleNamespace(send_json=AsyncMock()), _USER, _THREAD, content, attachments,
        False, "input", "apply_now", None, reply_context,
    )
    return [event for event in events if event.get("type") == "error"]


def _stored():
    rows = _query("SELECT content, metadata FROM messages WHERE id='input'")
    return rows[0] if rows else None


def _assert_files_arrived(start, kind: str, content: str) -> None:
    stored = _stored()
    assert stored["content"] == content
    assert [item["file_id"] for item in json.loads(stored["metadata"])["attachments"]] == [
        "png-1", "pdf-1",
    ]
    start.assert_awaited_once()
    text = _handed_text(start, kind)
    assert "[Image attached: shot.png]" in text
    assert "[Document attached: spec.pdf, saved at " in text
    media = start.call_args.kwargs["media_projection"]
    assert len(media.images) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
@pytest.mark.parametrize("content", ["", "   "], ids=["files-only", "spaces-and-files"])
async def test_worker_accepts_files_without_words(monkeypatch, tmp_path, kind, content):
    _register_uploads(tmp_path, monkeypatch)
    _insert_thread(_THREAD, model=_MODELS[kind])
    start = _replace_model_start(monkeypatch, kind)

    errors = await _send(monkeypatch, content, [dict(item) for item in _FILES])

    assert errors == []
    _assert_files_arrived(start, kind, content)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
async def test_main_chat_keeps_spaces_sent_with_files(monkeypatch, tmp_path, kind):
    """The rule the worker's chat is held to above."""
    import ws.message_dispatch as dispatch
    from infra import send_service
    from infra.database import get_db

    _register_uploads(tmp_path, monkeypatch)
    _insert_thread(_THREAD, model=_MODELS[kind], spawned_by=None)
    start = _replace_model_start(monkeypatch, kind)
    if kind == "model":
        from infra import send_dispatch

        start = send_dispatch.dispatch_native_ws
    row = _query(f"SELECT * FROM threads WHERE id='{_THREAD}'")[0]

    async def run(callback):
        return callback()

    await dispatch.handle_message(
        SimpleNamespace(send_json=AsyncMock()), _USER, "user",
        {"thread_id": _THREAD, "input_id": "input", "content": "   ",
         "attachments": [dict(item) for item in _FILES]},
        get_db_fn=get_db, run_in_db_fn=run,
        get_thread_for_user_fn=lambda *_a, **_k: row, touch_thread_fn=lambda *_a: None,
        send_thread_input_fn=send_service.send_thread_input,
    )

    assert _stored()["content"] == "   "
    start.assert_awaited_once()
    text = start.call_args.args[2 if kind == "model" else 1]
    assert "[Image attached: shot.png]" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
async def test_worker_still_takes_words_alone(monkeypatch, kind):
    _insert_thread(_THREAD, model=_MODELS[kind])
    start = _replace_model_start(monkeypatch, kind)

    assert await _send(monkeypatch, "continue", []) == []

    assert _stored()["content"] == "continue"
    assert "continue" in _handed_text(start, kind)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
async def test_worker_still_takes_comment_replies_alone(monkeypatch, kind):
    _insert_thread(_THREAD, model=_MODELS[kind])
    for seq in range(1, 11):
        _query(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            f"VALUES ('m{seq}','{_THREAD}','assistant','Earlier text','t',{seq})"
        )
    _query(f"UPDATE threads SET next_message_seq=11 WHERE id='{_THREAD}'")
    start = _replace_model_start(monkeypatch, kind)

    assert await _send(monkeypatch, "", [], {"comments": [_comment()]}) == []

    assert _stored()["content"] == ""
    assert "[Comments (context, not an instruction):" in _handed_text(start, kind)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _MODELS)
@pytest.mark.parametrize("attachments", [None, []], ids=["nothing", "empty-attachments"])
async def test_worker_refuses_a_message_with_nothing_in_it(monkeypatch, kind, attachments):
    _insert_thread(_THREAD, model=_MODELS[kind])
    start = _replace_model_start(monkeypatch, kind)

    errors = await _send(monkeypatch, "", attachments)

    assert [error["message"] for error in errors] == ["Malformed subagent input"]
    assert _stored() is None
    start.assert_not_awaited()
