"""The ``tool_results`` audit metric: what each tool's results cost the agent reading them.

Every seeded row is written by the code that writes it in production, so a fixture cannot
drift from what the metric reads:

* ``core.tool_result_delivery._result_metadata`` builds the row's metadata. It stamps
  ``tool_result_byte_count`` from the content it is handed, sets ``is_error`` only when the
  result failed, and resolves a ``tool_call`` wrapper's real tool through
  ``tools.tool_surface.dispatch_metadata``. So a size, a failure and a wrapped name all come
  from the writer, and the wrapper case is the wrapper's own arguments shape.
* The trimmed case runs the real retention pass, ``core.thread_lifecycle_trims``, over a row
  the builder wrote. Retention only trims a payload a checkpoint has already covered, so the
  test seeds the installed checkpoint that makes the row eligible -- the same seeding
  ``test_audit_reads`` uses -- and then asserts the stub the sweep left behind.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

_NOW = datetime.now(timezone.utc)
#: A window that holds every write the tests below make, well inside the seven days.
START = (_NOW - timedelta(days=1)).isoformat()
END = (_NOW + timedelta(days=1)).isoformat()
#: Naive UTC, the form ``infra.time.utc_now_iso`` writes into ``messages.created_at``.
CREATED = (_NOW - timedelta(hours=12)).replace(tzinfo=None).isoformat()
#: Older than any retention sweep's cutoff, so the trim pass covers it.
OLD = (_NOW - timedelta(days=30)).replace(tzinfo=None).isoformat()
#: The wrapper's own arguments shape, as ``tools.tool_surface.resolve_dispatch`` reads it.
WRAPPER_ARGUMENTS = {"name": "plan_read", "arguments": {}}


@pytest.fixture
def tool_audit(isolated_db, monkeypatch):
    """The caller's own database and the metric read through the real dispatch."""
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    connection = sqlite3.connect(isolated_db)
    connection.row_factory = sqlite3.Row  # the dispatch reads rows by name
    with connection:
        connection.execute("INSERT INTO projects(id,name,created_at,updated_at) "
                           "VALUES ('project-1','ProjectOne','t','t')")
        for name in ("caller", "agent-a", "agent-b"):
            connection.execute(
                "INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
                "VALUES (?, 'user-1','project-1',?,'t','t')", (name, name))
        # Another user's thread: every row it holds is out of scope.
        connection.execute(
            "INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
            "VALUES ('foreign-thread','foreign-user','project-1','Foreign','t','t')")
    return connection


def read(connection, *, since=START, until=END):
    """One read through ``infra.audit_reads``, the dispatch every caller goes through."""
    from api.audit_metric_readers import READERS
    from infra import audit_reads

    return audit_reads.read_audit_metric(
        "caller", "user-1", "tool_results", since=since, until=until,
        readers=READERS)["rows"][0]


_ids = iter(range(1, 1_000_000))


def tool_row(connection, thread_id, *, name="bash", arguments=None, size=10, is_error=False,
             at=CREATED, seq=None):
    """Store one tool result exactly as the delivery writer leaves it.

    ``size`` is the content's length in bytes, which is what the writer stamps as the
    result's size, so the stored row's content and its byte count agree.
    """
    from core.tool_result_delivery import _result_metadata

    content = "x" * size
    metadata = _result_metadata(
        turn_id="turn-1", assistant_step_id="step-1", provider_call_id=None,
        invocation_id=f"inv{next(_ids)}", name=name,
        arguments={} if arguments is None else arguments,
        content=content, is_error=is_error, extra_metadata=None)
    connection.execute(
        "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
        "VALUES (?,?,'tool',?,?,?,?)",
        (f"m{next(_ids)}", thread_id, content, json.dumps(metadata), at,
         next(_ids) if seq is None else seq))


def by_name(result):
    return {row["name"]: row for row in result["tools"]}


def test_counts_mean_p95_and_max_per_tool_across_threads(tool_audit):
    """One tool over two threads is one row; another tool is its own; a non-tool row is not counted."""
    connection = tool_audit
    with connection:
        for size in (100, 200):
            tool_row(connection, "agent-a", name="read_file", size=size)
        tool_row(connection, "agent-b", name="read_file", size=300)
        tool_row(connection, "agent-a", name="read_file", size=1000)
        tool_row(connection, "agent-a", name="bash", size=50)
        connection.execute(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
            "VALUES ('not-a-tool','agent-a','assistant','a long answer',NULL,?,900000)", (CREATED,))

    result = read(connection)
    rows = by_name(result)
    assert list(rows) == ["read_file", "bash"]  # biggest result total first
    assert rows["read_file"] == {"name": "read_file", "calls": 4, "total_bytes": 1600,
                                 "mean_bytes": 400, "p95_bytes": 1000, "max_bytes": 1000,
                                 "over_view_est": 0, "errors": 0, "size_unknown": 0,
                                 "unreadable": 0}
    assert rows["bash"]["calls"] == 1 and rows["bash"]["total_bytes"] == 50
    assert result["totals"] == {"calls": 5, "bytes": 1650, "errors": 0,
                                "over_view_est": 0, "size_unknown": 0, "unreadable": 0}


def test_a_window_over_seven_days_is_refused(tool_audit):
    """The same limit the other windowed reads enforce."""
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as refused:
        read(tool_audit, since=START, until=(_NOW + timedelta(days=7, hours=1)).isoformat())
    assert refused.value.category == "invalid_window"


def test_another_users_threads_are_out_of_scope(tool_audit):
    """A result size the caller does not own is neither listed nor summed."""
    connection = tool_audit
    with connection:
        tool_row(connection, "foreign-thread", name="read_file", size=999999)

    result = read(connection)
    assert result["tools"] == []
    assert result["totals"] == {"calls": 0, "bytes": 0, "errors": 0,
                                "over_view_est": 0, "size_unknown": 0, "unreadable": 0}


def test_a_row_whose_metadata_is_not_json_is_counted_not_refused(tool_audit):
    """json_extract raises on text that isn't JSON, which refused the whole read; now it counts.

    Each such row is a call, unnamed, of unknown size and unreadable; a good row beside it
    reads exactly as before. NaN, which json_extract reads as JSON5, stays readable, and NULL
    metadata reads as it always did: unnamed and of unknown size, but not unreadable. The BLOB
    has a JSONB header that json_valid(X, 4) accepts while json_extract raises on its body.
    """
    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", name="bash", size=50)
        for bad in ("", "not json", '{"tool_name":"bash"', bytes.fromhex("3c616263")):
            connection.execute(
                "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
                "VALUES (?,'agent-a','tool','x',?,?,?)",
                (f"m{next(_ids)}", bad, CREATED, next(_ids)))
        connection.execute(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
            "VALUES (?,'agent-a','tool','x',?,?,?)",
            (f"m{next(_ids)}", '{"tool_name":"read_file","tool_result_byte_count":7,"w":NaN}',
             CREATED, next(_ids)))
        connection.execute(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
            "VALUES (?,'agent-a','tool','x',NULL,?,?)", (f"m{next(_ids)}", CREATED, next(_ids)))

    result = read(connection)
    rows = by_name(result)
    assert rows["unnamed"]["calls"] == 5 and rows["unnamed"]["unreadable"] == 4
    assert rows["unnamed"]["size_unknown"] == 5 and rows["unnamed"]["total_bytes"] == 0
    assert rows["bash"]["calls"] == 1 and rows["bash"]["total_bytes"] == 50
    assert rows["bash"]["unreadable"] == 0
    assert rows["read_file"]["total_bytes"] == 7 and rows["read_file"]["unreadable"] == 0
    assert result["totals"]["calls"] == 7 and result["totals"]["unreadable"] == 4
    for counter in ("calls", "unreadable", "size_unknown", "errors"):
        assert result["totals"][counter] == sum(row[counter] for row in rows.values())


def test_a_refusal_logs_the_sqlite_error_class_and_message(tool_audit, caplog):
    """An unavailable refusal names its cause in the log, so it can be read without a guess."""
    import logging

    from infra import audit_reads

    def failing(*_args):
        raise sqlite3.OperationalError("malformed JSON")

    with caplog.at_level(logging.WARNING, logger="infra.audit_reads"):
        with pytest.raises(audit_reads.AuditReadError) as refused:
            audit_reads.read_audit_metric("caller", "user-1", "tool_results", since=START,
                                          until=END, readers={"tool_results": failing})
    assert refused.value.category == "unavailable"
    assert "audit read tool_results refused: OperationalError: malformed JSON" in caplog.text


def test_a_row_retention_trimmed_is_size_unknown_not_zero(tool_audit):
    """The real sweep stubs the payload and removes its byte count, so the size is unknown."""
    from core.thread_lifecycle import LifecycleConfig, RetentionReport
    from core.thread_lifecycle_trims import _trim_tool_payloads
    from infra.tool_retention_marker import TOOL_TRIM_MARKER

    connection = tool_audit
    with connection:
        # Retention only trims a payload a checkpoint has already covered.
        connection.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('boundary','agent-a','assistant','covered','t',2)")
        connection.execute(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES ('cp-1','agent-a',0,2,'boundary','idle','cold','installed',"
            "'x','x','x','x',0,'[]','t')")
        tool_row(connection, "agent-a", name="bash", size=400, at=OLD, seq=1)

    report = RetentionReport()
    _trim_tool_payloads(connection, _NOW, LifecycleConfig(tool_trim_after_days=7), report)
    assert report.tool_trimmed == 1
    with connection:
        stub = connection.execute("SELECT content FROM messages WHERE id LIKE 'm%' "
                                  "AND role='tool'").fetchone()[0]
    assert stub.startswith(TOOL_TRIM_MARKER)

    # The row is older than the sweep's cutoff, so the read has to look that far back.
    row = by_name(read(connection, since=(_NOW - timedelta(days=31)).isoformat(),
                       until=(_NOW - timedelta(days=29)).isoformat()))["bash"]
    assert row["calls"] == 1 and row["size_unknown"] == 1
    assert row["total_bytes"] == 0 and row["mean_bytes"] == 0
    assert row["p95_bytes"] == 0 and row["max_bytes"] == 0

    # A sized result beside the trimmed one: every size statistic covers the sized one alone.
    with connection:
        tool_row(connection, "agent-a", name="bash", size=1000, at=OLD)
    row = by_name(read(connection, since=(_NOW - timedelta(days=31)).isoformat(),
                       until=(_NOW - timedelta(days=29)).isoformat()))["bash"]
    assert row["calls"] == 2 and row["size_unknown"] == 1
    assert row["mean_bytes"] == row["p95_bytes"] == row["max_bytes"] == 1000


def test_error_rows_are_counted_and_an_unmarked_result_is_not_an_error(tool_audit):
    """Only a row that says it failed counts: the writer sets the key inside ``if is_error``."""
    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", name="bash", size=10, is_error=True)
        tool_row(connection, "agent-a", name="bash", size=10)

    row = by_name(read(connection))["bash"]
    assert row["calls"] == 2 and row["errors"] == 1


def test_over_view_counts_at_the_boundary(tool_audit):
    """Exactly at the cut is not over it; one byte over is."""
    from api.audit_tool_results import OVER_VIEW_BYTES

    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", name="read_file", size=OVER_VIEW_BYTES)
        tool_row(connection, "agent-a", name="read_file", size=OVER_VIEW_BYTES + 1)

    row = by_name(read(connection))["read_file"]
    assert row["calls"] == 2 and row["over_view_est"] == 1


def test_tools_past_the_listed_rows_fold_into_other(tool_audit):
    """``MAX_ROWS`` tools keep their own row and the rest are summed, so nothing drops out."""
    from infra.audit_reads import MAX_ROWS

    connection = tool_audit
    tools = MAX_ROWS + 5
    with connection:
        for index in range(tools):
            tool_row(connection, "agent-a", name=f"tool_{index:03d}", size=1000 - index)

    result = read(connection)
    rows = by_name(result)
    assert len(result["tools"]) == MAX_ROWS + 1
    assert rows["other"]["name"] == "other"
    # The five smallest fold, each one byte under the last listed tool's neighbour.
    folded = [1000 - index for index in range(MAX_ROWS, tools)]
    assert rows["other"]["calls"] == 5
    assert rows["other"]["total_bytes"] == sum(folded)
    assert rows["other"]["mean_bytes"] == folded[2]
    assert rows["other"]["max_bytes"] == folded[0]
    assert result["totals"]["calls"] == tools
    assert result["totals"]["bytes"] == sum(1000 - index for index in range(tools))


@pytest.mark.asyncio
async def test_an_agent_sees_a_two_hundred_tool_answer_whole(tool_audit):
    """The text ``audit_read`` returns for a big install fits the agent's view, unpreviewed."""
    from core.token_estimation import _estimate_tokens
    from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
    from infra import state
    from infra.audit_reads import MAX_ROWS
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    connection = tool_audit
    with connection:
        for index in range(200):
            tool_row(connection, "agent-a", name=f"a_connected_tool_with_a_long_name_{index:03d}",
                     size=20_000 + index, is_error=index % 7 == 0)

    registry = ToolRegistry()
    registry.register(AuditReadTool())
    bound = state._current_thread_id.set("caller")
    try:
        answer = await registry.execute(
            "audit_read", {"metric": "tool_results", "since": START, "until": END})
    finally:
        state._current_thread_id.reset(bound)
    assert len(json.loads(answer)["rows"][0]["tools"]) == MAX_ROWS + 1
    assert _estimate_tokens(answer) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS


def test_a_tool_call_wrapper_row_counts_under_the_real_tool(tool_audit):
    """The wrapper stores the real tool under ``tool_name``, so no ``tool_call`` row appears."""
    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", name="tool_call", arguments=WRAPPER_ARGUMENTS, size=700)

    rows = by_name(read(connection))
    assert "tool_call" not in rows
    assert rows["plan_read"]["calls"] == 1 and rows["plan_read"]["total_bytes"] == 700


@pytest.mark.asyncio
async def test_tool_registry_serves_the_metric(tool_audit):
    """The metric reaches an agent through ``audit_read`` itself, not only the dispatch."""
    from api.audit_tool_results import OVER_VIEW_BYTES
    from infra import state
    from infra.audit_reads import MAX_ROWS
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    tool = AuditReadTool()
    assert "tool_results" in tool.parameters["properties"]["metric"]["enum"]
    assert "tool_results" in tool.description
    assert f"over {OVER_VIEW_BYTES:,} bytes" in tool.description
    assert f"at most {MAX_ROWS} tools" in tool.description
    registry = ToolRegistry()
    registry.register(tool)
    token = state._current_thread_id.set("caller")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "tool_results", "since": START, "until": END}))
    finally:
        state._current_thread_id.reset(token)
    assert result["scope"] == "caller_user"