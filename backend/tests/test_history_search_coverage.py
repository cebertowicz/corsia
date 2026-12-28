"""``search_history`` never lets an empty answer read as "no such call was made".

A tool call's name and arguments live in its message's metadata, which the text index
doesn't hold, and retention replaces the text of old tool results.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from tools.query_search import SearchHistoryTool

THREAD = "t-coverage"
NO_PROOF = "doesn't show that a call was never made"


@pytest.fixture
def chat(isolated_db):  # noqa: ARG001 - isolated_db builds the schema
    """A chat with one tool call, its result, and one plain message."""
    from infra.database import get_db
    from infra.db_fts import _init_comment_fts, _init_messages_fts

    db = get_db()
    _init_messages_fts(db)
    _init_comment_fts(db)
    db.execute(
        "INSERT INTO threads(id,user_id,title,created_at,updated_at) VALUES (?,'u','Coverage','t','t')", (THREAD,)
    )
    call = {"id": "c1", "type": "function", "function": {
        "name": "delegate_stop", "arguments": json.dumps({"reason": "zebra"})}}
    rows = [
        ("assistant", "", {"step_type": "tool_calls", "llm_tool_calls": [call]}),
        ("tool", "Stopped: walrus", {"tool_call_id": "c1"}),
        ("assistant", "The beta build came before the alpha one.", {}),
    ]
    for seq, (role, content, metadata) in enumerate(rows, 1):
        db.execute(
            "INSERT INTO messages(id,thread_id,role,content,metadata,created_at,delivery_state,seq)"
            " VALUES (?,?,?,?,?,'2026-12-01T00:00:00Z','delivered',?)",
            (f"m{seq}", THREAD, role, content, json.dumps(metadata), seq),
        )
    db.commit()
    return db


@pytest.fixture
def trimmed_chat(chat):
    """The same chat after the real retention trim, two months later, with a checkpoint over it."""
    from core.thread_lifecycle import LifecycleConfig, RetentionReport
    from core.thread_lifecycle_trims import _trim_tool_payloads

    chat.execute(
        "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,through_message_id,trigger,mode,"
        "status,source_harness,source_model,writer_harness,writer_model,continuity_base_revision,"
        "continuity_base_snapshot_json,started_at) "
        "VALUES ('cp',?,0,3,'m3','idle','cold','installed','x','x','x','x',0,'[]','t')", (THREAD,)
    )
    chat.commit()
    report = RetentionReport()
    _trim_tool_payloads(chat, datetime(2027, 2, 1, tzinfo=UTC), LifecycleConfig(), report)
    assert report.tool_trimmed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("words", "sender"), [
    pytest.param("delegate_stop", None, id="tool_name"),
    pytest.param("zebra", None, id="argument"),
    pytest.param("walrus", "assistant", id="result_behind_a_sender_filter"),
])
async def test_an_empty_search_is_no_proof_that_a_call_was_not_made(chat, words, sender):  # noqa: ARG001
    result = await SearchHistoryTool().execute(words, thread_id=THREAD, sender=sender)

    assert result.startswith(f"No messages found matching '{words}' in thread {THREAD}")
    assert NO_PROOF in result


@pytest.mark.asyncio
async def test_a_trimmed_result_stops_matching_and_the_answer_allows_for_it(trimmed_chat):  # noqa: ARG001
    result = await SearchHistoryTool().execute("walrus", thread_id=THREAD)

    assert result.startswith("No messages found")
    assert "old tool results may be trimmed" in result and NO_PROOF in result


@pytest.mark.asyncio
async def test_the_description_matches_what_a_search_finds(chat):  # noqa: ARG001
    tool = SearchHistoryTool()
    assert "not tool calls" in tool.description and NO_PROOF in tool.description
    assert "quotation marks don't make a phrase" in tool.description

    # What it advises for finding a past call: words of the call's result, by either sender setting.
    assert "sender left out or set to tool" in tool.description
    for sender in (None, "tool"):
        assert "Stopped: walrus" in await tool.execute("walrus", thread_id=THREAD, sender=sender)
    # Quoted words still match in any order.
    found = await tool.execute('"alpha beta"', thread_id=THREAD)
    assert "came before" in found
    assert NO_PROOF not in found
