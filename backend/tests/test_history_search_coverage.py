"""``search_history`` says which part of history it searches.

A tool call's name and arguments live in its message's metadata, which the text index
doesn't hold. An empty answer that doesn't say so reads as "no such call was made".
"""

from __future__ import annotations

import json

import pytest

from tools.query_search import SearchHistoryTool

THREAD = "t-coverage"
NOT_CALLS = "not tool calls"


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


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["delegate_stop", "zebra"])
async def test_an_empty_search_says_tool_calls_were_not_searched(chat, words):  # noqa: ARG001
    result = await SearchHistoryTool().execute(words, thread_id=THREAD)

    assert result.startswith(f"No messages found matching '{words}' in thread {THREAD}\n")
    assert NOT_CALLS in result


@pytest.mark.asyncio
async def test_the_description_matches_what_a_search_finds(chat):  # noqa: ARG001
    tool = SearchHistoryTool()
    assert NOT_CALLS in tool.description
    assert "quotation marks don't make a phrase" in tool.description

    # What it advises for finding a past call: words of the call's result.
    assert "Stopped: walrus" in await tool.execute("walrus", thread_id=THREAD)
    # Quoted words still match in any order.
    found = await tool.execute('"alpha beta"', thread_id=THREAD)
    assert "came before" in found
    assert NOT_CALLS not in found
