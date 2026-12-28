"""The explicit agent-to-user update tool."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from infra.thread_input_types import TurnIdentity

TURN = TurnIdentity(turn_id="turn-1", turn_order=1)


def _own_node(db, thread_id: str, title: str = "Current task"):
    from plans import service

    plan = service.ensure_plan("thread", thread_id, db=db)
    node = service.add_node(
        plan.id,
        kind="task",
        title=title,
        acceptance_criteria="Done",
        db=db,
    )
    db.commit()
    return node


@pytest.mark.asyncio
async def test_post_update_writes_trimmed_agent_message_and_broadcasts(deleg_db, monkeypatch):
    from tools.post_update import PostUpdateTool

    node = _own_node(deleg_db, "sender-self")
    broadcast = AsyncMock()
    monkeypatch.setattr("tools.post_update.broadcast_message_rows", broadcast)

    result = await PostUpdateTool().execute(
        _thread_id="sender-self", text="  The focused check passed.  ", node_id=node.id,
        _host_access_turn_identity=TURN,
    )

    assert result.startswith("Update saved as message ")
    assert result.endswith("The person already has this text; don't repeat it in your closing text.")
    row = deleg_db.execute(
        "SELECT role, content, metadata FROM messages WHERE thread_id='sender-self'"
    ).fetchone()
    assert row["role"] == "assistant"
    assert row["content"] == "The focused check passed."
    assert json.loads(row["metadata"]) == {"for_user": True, "turn_id": "turn-1", "node_id": node.id}
    broadcast.assert_awaited_once_with("sender-self", (result.splitlines()[0].removeprefix("Update saved as message ").removesuffix("."),))


@pytest.mark.asyncio
async def test_replaced_update_receipt_carries_attention_notice(deleg_db, monkeypatch):
    from core.attention_notice import attention_notice
    from tools.post_update import PostUpdateTool

    monkeypatch.setattr("tools.post_update.broadcast_message_rows", AsyncMock())
    monkeypatch.setattr("infra.send_broadcast.broadcast_replacement", AsyncMock())
    events = []
    monkeypatch.setattr("core.attention_notice.emit_product_event", lambda *a, **k: events.append(k))
    tool = PostUpdateTool()
    original = await tool.execute(_thread_id="sender-self", text="Original update.", _host_access_turn_identity=TURN)
    original_id = original.splitlines()[0].removeprefix("Update saved as message ").removesuffix(".")
    original_args = {"text": "Original update."}
    assert attention_notice(thread_id="sender-self", tool_name="post_update", arguments=original_args, result=original)
    args = {"text": "Replacement is ready.", "replace": [original_id], "replace_reason": "updates"}
    receipt = await tool.execute(_thread_id="sender-self", _host_access_turn_identity=TURN, **args)
    assert receipt.startswith("Update saved as message ")
    rendered = attention_notice(thread_id="sender-self", tool_name="post_update", arguments=args, result=receipt)
    assert rendered and "Your update: 3 words" in rendered
    assert rendered.endswith("(replace it while it is unseen)")
    assert events[-1]["properties"]["handover"] == "update"
    # What the Measurement updates series read: the notice stamps its time once, and the replace path
    # stamps the old row after it.
    row = deleg_db.execute(
        "SELECT update_kind,notice_at,replaced_at FROM message_update_state WHERE message_id=?",
        (original_id,)).fetchone()
    assert row["update_kind"] == "post_update"
    assert row["notice_at"] and row["notice_at"] <= row["replaced_at"]
    first_notice = row["notice_at"]
    attention_notice(thread_id="sender-self", tool_name="post_update", arguments=original_args, result=original)
    assert deleg_db.execute("SELECT notice_at FROM message_update_state WHERE message_id=?",
                            (original_id,)).fetchone()["notice_at"] == first_notice


@pytest.mark.asyncio
async def test_post_update_reaches_a_live_thread_without_reload(deleg_db, monkeypatch):
    """The real broadcast path (unmocked) must publish the update, not silently drop it."""
    from infra import state
    from tools.post_update import PostUpdateTool

    events: list[dict] = []
    monkeypatch.setattr(
        state, "broadcast_to_thread", lambda _thread_id, payload: events.append(payload),
    )

    result = await PostUpdateTool().execute(
        _thread_id="sender-self", text="Live update", _host_access_turn_identity=TURN,
    )

    assert result.startswith("Update saved as message ")
    assert events, "post_update's message must reach a live thread immediately, not only after reload"
    message = events[0]["message"]
    assert message["role"] == "assistant"
    assert message["content"] == "Live update"


@pytest.mark.asyncio
async def test_post_update_without_a_calling_turn_refuses_and_writes_nothing(deleg_db):
    from tools.post_update import PostUpdateTool

    result = await PostUpdateTool().execute(_thread_id="sender-self", text="Orphan")

    assert result == "Error: Nothing was saved. The calling turn could not be resolved."
    assert deleg_db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_post_update_rejects_empty_and_too_long_text_without_writing(deleg_db):
    from tools.post_update import PostUpdateTool

    tool = PostUpdateTool()
    assert tool.parameters["properties"]["text"]["minLength"] == 1
    assert await tool.execute(_thread_id="sender-self", text=" \n ") == (
        "Error: Nothing was saved. text must be non-empty after trimming."
    )
    assert await tool.execute(_thread_id="sender-self", text="x" * 2_001) == (
        "Error: Nothing was saved. text must be at most 2,000 characters; put longer detail in a linked document."
    )
    assert deleg_db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["[c12.3][c12.4] Both are fixed.", "Done.\n\n[c12.3] [c12.4] Both are fixed."])
async def test_an_answer_naming_two_comments_is_refused_with_the_way_to_send_it(deleg_db, caplog, text):
    from tools.post_update import PostUpdateTool

    result = await PostUpdateTool().execute(_thread_id="sender-self", text=text, _host_access_turn_identity=TURN)

    assert result == (
        "Error: Nothing was saved. An answer shows in one comment's thread, so it starts with one comment id; "
        "this one starts with [c12.3][c12.4]. Send a post_update for each comment, starting with its id and holding "
        "only its own answer. If two comments ask the same thing, answer in one; in the other, say in a few words which "
        "comment has the answer, without its id: the person never sees ids."
    )
    assert "post_update refused an answer naming 2 comments, thread sender-self" in caplog.text
    assert deleg_db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='sender-self'").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "[c12.3] Fixed.", "[c12.3] Fixed.\n\n[c12.4] Not yet.", "[c12.3][c12.3] Fixed.", "Fixed, as [c12.3][c12.4] asked.",
])
async def test_answers_naming_one_comment_each_are_sent(deleg_db, monkeypatch, text):
    from tools.post_update import PostUpdateTool

    monkeypatch.setattr("tools.post_update.broadcast_message_rows", AsyncMock())
    result = await PostUpdateTool().execute(_thread_id="sender-self", text=text, _host_access_turn_identity=TURN)

    assert result.startswith("Update saved as message ")


@pytest.mark.asyncio
async def test_post_update_rejects_a_foreign_plan_node_without_writing(deleg_db):
    from tools.post_update import PostUpdateTool

    deleg_db.execute(
        "INSERT INTO threads (id,user_id,model,title,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("other-thread", "u-test", "claude-code/opus", "Other", "t", "t"),
    )
    foreign = _own_node(deleg_db, "other-thread", "Foreign task")

    result = await PostUpdateTool().execute(
        _thread_id="sender-self", text="Do not write", node_id=foreign.id,
        _host_access_turn_identity=TURN,
    )

    assert result == (
        "Error: Nothing was saved. node_id is not a node in your plan; omit it or use a node from plan_read."
    )
    assert deleg_db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_post_update_retry_key_reuses_the_durable_message(deleg_db, monkeypatch):
    from tools.post_update import PostUpdateTool

    broadcast = AsyncMock()
    monkeypatch.setattr("tools.post_update.broadcast_message_rows", broadcast)
    tool = PostUpdateTool()
    first = await tool.execute(
        _thread_id="sender-self", text="Saved once", idempotency_key="update-1",
        _host_access_turn_identity=TURN,
    )
    second = await tool.execute(
        _thread_id="sender-self", text="Saved once", idempotency_key="update-1",
        _host_access_turn_identity=TURN,
    )

    assert first == second
    assert deleg_db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    broadcast.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_retry_of_an_older_saved_answer_to_two_comments_returns_its_receipt(deleg_db):
    from infra.queries import insert_message
    from tools.post_update import PostUpdateTool

    text = "[c12.3][c12.4] Both are fixed."
    insert_message("sender-self", "assistant", text,
                   {"for_user": True, "turn_id": "turn-1", "post_update_idempotency_key": "both"},
                   msg_id="saved-before", db=deleg_db, created_at="2026-01-01")
    deleg_db.commit()

    result = await PostUpdateTool().execute(
        _thread_id="sender-self", text=text, idempotency_key="both", _host_access_turn_identity=TURN)

    assert result == "Update saved as message saved-before."


def test_post_update_catalog_summary_stays_short_while_description_keeps_guidance():
    from tools.catalog_entries import POST_UPDATE_ATTENTION_GUIDANCE, POST_UPDATE_SUMMARY, TOOL_CATALOG
    from tools.post_update import PostUpdateTool

    summary = TOOL_CATALOG["post_update"].summary
    description = PostUpdateTool().description

    assert summary == POST_UPDATE_SUMMARY
    assert "\n" not in summary
    assert POST_UPDATE_ATTENTION_GUIDANCE in description
    assert description.startswith(summary + ". ")


def test_post_update_reaches_native_claude_code_and_codex(tmp_path):
    from subagents.codex_app_server_events import to_dynamic_tool_specs
    from subagents.harness_tool_bridge import build_tool_registry, dynamic_tool_definitions
    from subagents.corsia_mcp_server import mcp_tool_payloads

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    registry = build_tool_registry(str(workspace))
    external = dynamic_tool_definitions(registry)
    cc = {tool["name"] for tool in mcp_tool_payloads(external)}
    codex = {tool["name"] for tool in to_dynamic_tool_specs(external)}

    assert "post_update" in registry.tool_names
    assert {"tools_load", "tool_call", "post_update"} <= cc
    assert {"tools_load", "tool_call", "post_update"} <= codex
