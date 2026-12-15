"""The ``tool_results`` audit metric: what each tool's results cost the agent reading them.

The rows are seeded the way their writers store them: ``core.tool_result_delivery.
_result_metadata`` names the tool under ``name``, the ``tool_call`` wrapper adds the real
tool under ``tool_name`` (``tools.tool_surface.dispatch_metadata``),
``core.tool_result_projection.tool_result_integrity_metadata`` stamps
``tool_result_byte_count``, and ``is_error`` appears only on a result that failed. Retention
removes the byte count when it stubs a payload (``core.thread_lifecycle_trims._trim_batch``),
so the trimmed case seeds a stub's content with no count at all.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from infra.tool_retention_marker import TOOL_TRIM_MARKER

_NOW = datetime.now(timezone.utc)
#: A window that holds every write the tests below make, well inside the seven days.
START = (_NOW - timedelta(days=1)).isoformat()
END = (_NOW + timedelta(days=1)).isoformat()
#: Naive UTC, the form ``infra.time.utc_now_iso`` writes into ``messages.created_at``.
CREATED = (_NOW - timedelta(hours=12)).replace(tzinfo=None).isoformat()


@pytest.fixture
def tool_audit(isolated_db, monkeypatch):
    """The caller's own database, the metric read through the real dispatch, and the db."""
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
    from api.audit_tool_results import read_tool_results
    from infra import audit_reads

    return audit_reads.read_audit_metric(
        "caller", "user-1", "tool_results", since=since, until=until,
        tool_results_reader=read_tool_results)["rows"][0]


_ids = iter(range(1, 1_000_000))


def tool_row(connection, thread_id, metadata, *, content="result", at=CREATED):
    """One stored tool row, as the delivery writer leaves it."""
    connection.execute(
        "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
        "VALUES (?,?,'tool',?,?,?,?)",
        (f"m{next(_ids)}", thread_id, content, json.dumps(metadata), at, next(_ids)))


def sized(name, count, size, *, thread_id="agent-a", **extra):
    """``count`` results of one tool, each of ``size`` bytes."""
    return [
        {"name": name, "tool_result_byte_count": size, **extra} for _ in range(count)
    ]


def by_name(result):
    return {row["name"]: row for row in result["tools"]}


def test_counts_mean_p95_and_max_per_tool_across_threads(tool_audit):
    """One tool over two threads is one row; another tool is its own; a non-tool row is not counted."""
    connection = tool_audit
    with connection:
        for metadata in sized("read_file", 1, 100) + sized("read_file", 1, 200):
            tool_row(connection, "agent-a", metadata)
        tool_row(connection, "agent-b", {"name": "read_file", "tool_result_byte_count": 300})
        tool_row(connection, "agent-a", {"name": "read_file", "tool_result_byte_count": 1000})
        tool_row(connection, "agent-a", {"name": "bash", "tool_result_byte_count": 50})
        connection.execute(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
            "VALUES ('not-a-tool','agent-a','assistant','a long answer',NULL,?,900000)", (CREATED,))

    result = read(connection)
    rows = by_name(result)
    assert list(rows) == ["read_file", "bash"]  # biggest result total first
    assert rows["read_file"] == {"name": "read_file", "calls": 4, "total_bytes": 1600,
                                 "mean_bytes": 400, "p95_bytes": 1000, "max_bytes": 1000,
                                 "over_view_est": 0, "errors": 0, "size_unknown": 0}
    assert rows["bash"]["calls"] == 1 and rows["bash"]["total_bytes"] == 50
    assert result["totals"] == {"calls": 5, "bytes": 1650, "errors": 0,
                                "over_view_est": 0, "size_unknown": 0}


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
        tool_row(connection, "foreign-thread", {"name": "read_file", "tool_result_byte_count": 999999})

    result = read(connection)
    assert result["tools"] == []
    assert result["totals"] == {"calls": 0, "bytes": 0, "errors": 0,
                                "over_view_est": 0, "size_unknown": 0}


def test_a_trimmed_row_with_no_byte_count_is_size_unknown_not_zero(tool_audit):
    """Retention stubs the payload and removes the count, so the size is unknown."""
    connection = tool_audit
    stub = (f"{TOOL_TRIM_MARKER} after 7d retention -- 46000 chars, 12 lines]")
    with connection:
        tool_row(connection, "agent-a", {"name": "bash"}, content=stub)

    row = by_name(read(connection))["bash"]
    assert row["calls"] == 1 and row["size_unknown"] == 1
    assert row["total_bytes"] == 0 and row["mean_bytes"] == 0
    assert row["p95_bytes"] == 0 and row["max_bytes"] == 0


def test_error_rows_are_counted_and_an_unmarked_result_is_not_an_error(tool_audit):
    """Only a row that says it failed counts: the writer sets the key inside ``if is_error``."""
    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", {"name": "bash", "tool_result_byte_count": 10,
                                         "is_error": True})
        tool_row(connection, "agent-a", {"name": "bash", "tool_result_byte_count": 10})

    row = by_name(read(connection))["bash"]
    assert row["calls"] == 2 and row["errors"] == 1


def test_over_view_counts_at_the_boundary(tool_audit):
    """Exactly at the estimate's cut is not over it; one byte over is."""
    from api.audit_tool_results import OVER_VIEW_BYTES

    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", {"name": "read_file",
                                         "tool_result_byte_count": OVER_VIEW_BYTES})
        tool_row(connection, "agent-a", {"name": "read_file",
                                         "tool_result_byte_count": OVER_VIEW_BYTES + 1})

    row = by_name(read(connection))["read_file"]
    assert row["calls"] == 2 and row["over_view_est"] == 1


def test_tools_past_the_listed_rows_fold_into_other(tool_audit):
    """Thirty tools keep their own row and the rest are summed, so nothing drops out."""
    connection = tool_audit
    with connection:
        for index in range(35):
            tool_row(connection, "agent-a",
                     {"name": f"tool_{index:03d}", "tool_result_byte_count": 1000 - index})

    result = read(connection)
    rows = by_name(result)
    assert len(result["tools"]) == 31
    assert rows["other"]["name"] == "other"
    # The five smallest fold: tool_030..tool_034, 970 down to 966 bytes each.
    assert rows["other"]["calls"] == 5
    assert rows["other"]["total_bytes"] == 966 + 967 + 968 + 969 + 970
    assert rows["other"]["mean_bytes"] == 968
    assert rows["other"]["max_bytes"] == 970
    assert result["totals"]["calls"] == 35
    assert result["totals"]["bytes"] == sum(1000 - index for index in range(35))


def test_two_hundred_tools_stay_under_the_size_bound(tool_audit):
    """The whole point of the fold: a big install still answers in a small result."""
    connection = tool_audit
    with connection:
        for index in range(200):
            tool_row(connection, "agent-a", {"name": f"tool_{index:03d}",
                                             "tool_result_byte_count": 40000 + index,
                                             "is_error": index % 7 == 0})

    payload = json.dumps(read(connection), separators=(",", ":"))
    assert len(payload) < 12_000, len(payload)


def test_a_tool_call_wrapper_row_counts_under_the_real_tool(tool_audit):
    """The wrapper stores the real tool under ``tool_name``, so no ``tool_call`` row appears."""
    connection = tool_audit
    with connection:
        tool_row(connection, "agent-a", {"name": "tool_call", "tool_name": "plan_read",
                                         "dispatcher": "tool_call",
                                         "tool_result_byte_count": 700})

    rows = by_name(read(connection))
    assert "tool_call" not in rows
    assert rows["plan_read"]["calls"] == 1 and rows["plan_read"]["total_bytes"] == 700