from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3

import pytest

from tools.query_helpers import format_history_results, search_messages_fts
from tools.query_projects import GetThreadHistoryTool, _history_line


@dataclass
class _Result:
    one: dict | None = None
    all: list[dict] | None = None

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.all or []


def _create_threads(db):
    from infra.schema import SCHEMA_SQL

    definition = SCHEMA_SQL.split("CREATE TABLE IF NOT EXISTS threads (", 1)[1].split(");", 1)[0]
    db.execute("CREATE TABLE threads (" + definition + ")")
    from infra.message_update_schema import MESSAGE_UPDATE_SCHEMA_SQL
    db.executescript(MESSAGE_UPDATE_SCHEMA_SQL)


def _create_fts(db, rowids: range) -> None:
    """The two indexes a search reads: messages, and person inputs' chat comments (empty here)."""
    from infra.chat_comment_schema import CHAT_COMMENT_SCHEMA_SQL

    db.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(content)")
    for rowid in rowids:
        db.execute("INSERT INTO messages_fts(rowid, content) VALUES (?, 'alpha')", (rowid,))
    db.executescript(CHAT_COMMENT_SCHEMA_SQL)
    db.execute("CREATE VIRTUAL TABLE comment_fts USING fts5(words, content='', contentless_delete=1)")


class _HistoryDb:
    def __init__(self, title: str | None, rows: list[dict]) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        _create_threads(self.db)
        self.db.execute("CREATE TABLE messages (id TEXT, seq INTEGER, thread_id TEXT, role TEXT, content TEXT, metadata TEXT, created_at TEXT, delivery_state TEXT)")
        if title is not None:
            self.db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('thread-1','u',?,'t','t')", (title,))
        self.db.executemany(
            "INSERT INTO messages VALUES ('m' || ?, ?, 'thread-1', ?, ?, ?, ?, 'delivered')",
            [(r['seq'], r['seq'], r['role'], r['content'], r['metadata'], r['created_at']) for r in rows],
        )

    def execute(self, sql: str, params):
        return self.db.execute(sql, params)

    def close(self) -> None:
        self.db.close()


async def _run_inline(fn):
    return fn()


def _message(*, seq: int = 1) -> dict:
    return {
        "seq": seq,
        "role": "user",
        "content": "hello",
        "metadata": None,
        "created_at": "2026-09-06T04:00:00Z",
    }


def _history_row(*, role: str, content: str, seq: int = 7) -> dict:
    return {
        "seq": seq,
        "role": role,
        "content": content,
        "metadata": None,
        "created_at": "2026-09-06T04:00:00Z",
    }


@pytest.mark.parametrize("role", ["user", "assistant", "system"])
def test_history_line_marks_clipped_messages_in_preview(role):
    content = "m" * 501

    line = _history_line(_history_row(role=role, content=content), "preview")

    assert line.endswith(
        content[:500]
        + "… [trimmed, 501 chars total — for this one message "
        "call again with from_seq=7, to_seq=7, tool_output='full']"
    )


def test_history_line_marks_clipped_messages_in_omit_mode():
    content = "m" * 501

    line = _history_line(_history_row(role="user", content=content), "omit")

    assert line.endswith(
        content[:500]
        + "… [trimmed, 501 chars total — for this one message "
        "call again with from_seq=7, to_seq=7, tool_output='full']"
    )


@pytest.mark.parametrize("role", ["user", "assistant", "system"])
def test_history_line_returns_whole_messages_in_full(role):
    content = "m" * 501

    line = _history_line(_history_row(role=role, content=content), "full")

    assert line.endswith(content)
    assert "[trimmed," not in line


def test_history_line_preserves_tool_preview():
    content = "t" * 241

    line = _history_line(_history_row(role="tool", content=content), "preview")

    assert line.endswith(
        content[:240]
        + "… [trimmed, 241 chars total — for this one result "
        "call again with from_seq=7, to_seq=7, tool_output='full']"
    )


@pytest.mark.asyncio
async def test_get_thread_history_omits_tool_rows(monkeypatch):
    import infra.database
    import tools.query_projects as query_projects

    rows = [
        _history_row(role="user", content="visible", seq=1),
        _history_row(role="tool", content="hidden", seq=2),
    ]

    monkeypatch.setattr(query_projects, "run_in_db", _run_inline)
    monkeypatch.setattr(infra.database, "get_db", lambda: _HistoryDb("Planning", rows))

    result = await GetThreadHistoryTool().execute("thread-1", tool_output="omit")

    assert "visible" in result
    assert "hidden" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "rows", "expected"),
    [
        ("Planning", [_message()], 'Thread "Planning" (thread-1) — 1 messages:'),
        ("Planning", [], "No messages found in thread 'thread-1'"),
        (None, [], "Error: Thread 'thread-1' not found"),
    ],
)
async def test_get_thread_history_tool_uses_one_thread_vocabulary(
    monkeypatch, title, rows, expected
):
    import infra.database
    import tools.query_projects as query_projects

    monkeypatch.setattr(query_projects, "run_in_db", _run_inline)
    monkeypatch.setattr(infra.database, "get_db", lambda: _HistoryDb(title, rows))

    tool = GetThreadHistoryTool()
    assert tool.name == "get_thread_history"
    assert "thread" in tool.description.lower()
    assert expected in await tool.execute("thread-1")


def test_search_history_uses_durable_sender_schema():
    from tools.query_helpers import SENDER_CLASSES
    from tools.query_search import SearchHistoryTool

    tool = SearchHistoryTool()
    parameters = tool.parameters["properties"]

    assert "role" not in parameters
    assert parameters["sender"]["enum"] == list(SENDER_CLASSES)
    assert all(sender in tool.description for sender in SENDER_CLASSES)


def test_history_results_label_thread_identity_and_title():
    rows = [
        {
            "content": "alpha",
            "metadata": None,
            "title": "Planning",
            "bm25_score": None,
            "thread_id": "thread-1",
            "created_at": "2026-09-06T04:00:00Z",
            "role": "user",
            "sender": "human",
        }
    ]
    result = format_history_results(rows, "plan", "thread-1", "human")

    assert result == (
        "Found 1 message(s) matching 'plan' in thread thread-1 from sender human:\n\n"
        "[2026-09-06T04:00] HUMAN | thread_id: thread-1 | \"Planning\":\n"
        "  alpha"
    )
    assert format_history_results([], "plan", "thread-1", "human") == (
        "No messages found matching 'plan' in thread thread-1 from sender human\n"
        "Every word must be in one message. Tool calls (a call's tool name and arguments) aren't searched "
        "and old tool results may be trimmed, so this doesn't show that a call was never made."
    )


@pytest.mark.parametrize("with_fts", [True, False])
def test_message_search_returns_thread_identity_and_title(with_fts):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    _create_threads(db)
    db.execute(
        "CREATE TABLE messages (id TEXT, thread_id TEXT, role TEXT, content TEXT, "
        "metadata TEXT, created_at TEXT, delivery_state TEXT, seq INTEGER)"
    )
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('thread-1','u','Planning','t','t')")
    db.execute(
        "INSERT INTO messages VALUES "
        "('message-1', 'thread-1', 'user', 'alpha', NULL, '2026-09-06T04:00:00Z', 'delivered', 1)"
    )
    if with_fts:
        _create_fts(db, range(1, 2))

    rows = search_messages_fts(db, "alpha")

    assert len(rows) == 1
    assert rows[0]["thread_id"] == "thread-1"
    assert rows[0]["title"] == "Planning"
    assert rows[0]["sender"] == "human"
    db.close()


@pytest.mark.parametrize("with_fts", [True, False])
def test_message_search_filters_and_labels_durable_sender_class(with_fts):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    _create_threads(db)
    db.execute(
        "CREATE TABLE messages (id TEXT, thread_id TEXT, role TEXT, content TEXT, "
        "metadata TEXT, created_at TEXT, delivery_state TEXT, seq INTEGER)"
    )
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('thread-1','u','Planning','t','t')")
    messages = [
        ("human", "user", {}),
        ("agent", "user", {"sender_kind": "agent"}),
        ("result", "user", {"sender_kind": "agent", "completion": True}),
        ("event", "system", {"routed_event": "github.pull_request"}),
        # The v20 migration shape: its specific plan event, not origin, identifies a wake.
        ("wake", "system", {
            "type": "context_event", "event_disposition": "wake",
            "event_type": "plan.child_returned", "origin": "plan",
            "plan_id": "p1", "node_id": "n1",
        }),
        ("decision-answer", "system", {
            "type": "context_event", "event_disposition": "wake",
            "event_type": "plan.decision_answered", "origin": "plan",
            "plan_id": "p1", "decision_id": "d1",
        }),
        ("assistant-plan", "assistant", {"origin": "plan", "plan_node_id": "n1"}),
        ("receipt", "system", {
            "type": "activity_receipt", "event_type": "usage.recording_failed",
            "origin": "plan", "plan_node_id": "n1",
        }),
        ("agent-assistant", "assistant", {"sender_kind": "agent"}),
        ("event-assistant", "assistant", {"routed_event": "github.pull_request"}),
        ("digest", "system", {"type": "context_event", "event_disposition": "passive"}),
    ]
    db.executemany(
        "INSERT INTO messages VALUES (?, 'thread-1', ?, 'alpha', ?, '2026-09-06T04:00:00Z', 'delivered', 1)",
        [(message_id, role, json.dumps(metadata)) for message_id, role, metadata in messages],
    )
    if with_fts:
        _create_fts(db, range(1, len(messages) + 1))

    by_sender = {
        sender: search_messages_fts(db, "alpha", sender=sender)[0]["id"]
        for sender in (
            "human", "agent_send", "subagent_result", "routed_event", "plan_wake",
            "system_digest", "assistant", "system",
        )
    }

    assert by_sender == {
        "human": "human",
        "agent_send": "agent",
        "subagent_result": "result",
        "routed_event": "event",
        "plan_wake": "wake",
        "system_digest": "digest",
        "assistant": "assistant-plan",
        "system": "receipt",
    }
    assert {
        row["id"] for row in search_messages_fts(db, "alpha", sender="plan_wake")
    } == {"wake", "decision-answer"}
    assert "SUBAGENT RESULT" in format_history_results(
        search_messages_fts(db, "alpha", sender="subagent_result"),
        "alpha",
        "thread-1",
        "subagent_result",
    )
    db.close()


# --- History reads name who switched the model ---

SWITCH_THREAD = "t-switch"
SWITCH_USER = "u-switch"


@pytest.fixture
def switch_db(isolated_db, monkeypatch):  # noqa: ARG001 - isolated_db builds the schema
    """One thread with the search indexes, like the chat-comment history tests."""
    from infra.database import get_db
    from infra.db_fts import _init_comment_fts, _init_messages_fts

    db = get_db()
    db.execute(
        "INSERT INTO threads(id,user_id,model,title,created_at,updated_at) VALUES (?,?,'m','Switches','t','t')",
        (SWITCH_THREAD, SWITCH_USER),
    )
    _init_messages_fts(db)
    _init_comment_fts(db)
    db.commit()

    async def inline(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr("tools.query_projects.run_in_db", inline)
    return db


def _receipt_meta(*, reason, actor_thread=None, actor_title=None, with_event_type=True):
    meta = {
        "type": "activity_receipt",
        "receipt_type": "model_switch",
        "reason": reason,
        "continuity": "the same harness conversation continues with the selected model",
    }
    if with_event_type:
        meta["event_type"] = "model.switched"
    if actor_thread:
        meta["actor_thread"] = actor_thread
    if actor_title:
        meta["actor_title"] = actor_title
    return meta


def _store_switch(switch_db, seq, meta, text="Switched to model-b"):
    switch_db.execute(
        "INSERT INTO messages(id,thread_id,role,content,metadata,created_at,delivery_state,seq)"
        " VALUES (?,?,?,?,?,?,'delivered',?)",
        (f"sw{seq}", SWITCH_THREAD, "system", text, json.dumps(meta),
         f"2026-12-01T00:00:{seq:02d}Z", seq),
    )
    switch_db.commit()


async def _history(switch_db) -> str:  # noqa: ARG001 - the fixture points get_db at the isolated db
    return await GetThreadHistoryTool().execute(SWITCH_THREAD, _user_id=SWITCH_USER)


@pytest.mark.asyncio
async def test_agent_switch_names_the_agent(switch_db):
    """The receipt written by the real breadcrumb keeps its stored shape."""
    from thread.model_row import _insert_model_switch_breadcrumb

    _insert_model_switch_breadcrumb(
        switch_db, SWITCH_THREAD, "model-b", "model-a",
        now="2026-12-01T00:00:01Z",
        reason="needs a larger context",
        actor_thread_id="thread-agent-1",
        actor_title="Research Lane",
    )
    switch_db.commit()

    out = await _history(switch_db)

    assert (
        'SYSTEM: Switched to model-b (by agent "Research Lane", thread thread-agent-1; '
        "reason: needs a larger context)" in out
    )


@pytest.mark.asyncio
async def test_person_switch_says_by_the_person(switch_db):
    _store_switch(switch_db, 1, _receipt_meta(reason="harness_model_switch"))

    out = await _history(switch_db)

    assert "SYSTEM: Switched to model-b (by the person)" in out
    assert "harness_model_switch" not in out


@pytest.mark.asyncio
async def test_switch_with_no_actor_records_nothing_as_person(switch_db):
    _store_switch(switch_db, 1, _receipt_meta(reason="resume after checkpoint"))
    _store_switch(switch_db, 2, _receipt_meta(reason="", with_event_type=False))

    out = await _history(switch_db)

    assert (
        "SYSTEM: Switched to model-b (actor not recorded; reason: resume after checkpoint)" in out
    )
    assert "SYSTEM: Switched to model-b (actor not recorded)" in out


@pytest.mark.asyncio
async def test_agent_switch_with_the_persons_reason_still_names_the_agent(switch_db):
    _store_switch(
        switch_db, 1,
        _receipt_meta(reason="harness_model_switch", actor_thread="thread-agent-2", actor_title="Ops Lane"),
    )

    out = await _history(switch_db)

    assert (
        "SYSTEM: Switched to model-b (by agent \"Ops Lane\", thread thread-agent-2; "
        "reason: harness_model_switch)" in out
    )


@pytest.mark.asyncio
async def test_switch_actor_free_text_cannot_fake_a_line(switch_db):
    _store_switch(
        switch_db, 1,
        _receipt_meta(
            reason="first\n  indented second",
            actor_thread="thread-agent-3",
            actor_title="Ops\nLane  Two",
        ),
    )

    out = await _history(switch_db)

    line = next(part for part in out.splitlines() if part.startswith("#"))
    assert line == (
        "#1 [2026-12-01T00:00] SYSTEM: Switched to model-b "
        '(by agent "Ops Lane Two", thread thread-agent-3; reason: first indented second)'
    )


@pytest.mark.asyncio
async def test_other_rows_read_exactly_as_before(switch_db):
    switch_db.execute(
        "INSERT INTO messages(id,thread_id,role,content,metadata,created_at,delivery_state,seq)"
        " VALUES ('plain',?, 'system', 'Summarized earlier context', ?, '2026-12-01T00:00:01Z','delivered', 1)",
        (SWITCH_THREAD, json.dumps({"type": "context_event", "event_type": "checkpoint"})),
    )
    switch_db.execute(
        "INSERT INTO messages(id,thread_id,role,content,metadata,created_at,delivery_state,seq)"
        " VALUES ('broken',?, 'system', 'Switched to model-b', 'not json', '2026-12-01T00:00:02Z','delivered', 2)",
        (SWITCH_THREAD,),
    )
    switch_db.commit()

    out = await _history(switch_db)

    assert "SYSTEM: Summarized earlier context" in out
    assert "SYSTEM: Switched to model-b\n" in out + "\n"  # malformed metadata: text alone
    assert "actor not recorded" not in out
    assert "by the person" not in out


@pytest.mark.asyncio
async def test_search_history_names_who_switched(switch_db):
    from infra.thread_confinement import Reader
    from tools.query_helpers import format_history_results, search_messages_fts

    _store_switch(
        switch_db, 1,
        _receipt_meta(reason="needs a larger context", actor_thread="thread-agent-1", actor_title="Research Lane"),
    )
    _store_switch(switch_db, 2, _receipt_meta(reason="harness_model_switch"))

    rows = search_messages_fts(switch_db, "Switched", reader=Reader.person())
    out = format_history_results(rows, "Switched", SWITCH_THREAD)

    assert (
        '(by agent "Research Lane", thread thread-agent-1; reason: needs a larger context)' in out
    )
    assert "(by the person)" in out
