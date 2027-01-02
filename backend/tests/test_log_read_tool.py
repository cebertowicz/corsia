"""log_read: conductor gating, filters, and the response-size bound."""

from __future__ import annotations

from infra.corsia_agent import ensure_corsia_agent, get_corsia_agent, set_corsia_agent
from infra.conductor import (
    ensure_project_conductor, get_project_conductor, get_scope_coordinator,
    set_project_conductor, set_scope_coordinator,
)

import json
import sqlite3
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from infra.otel_logs.capture import CapturedRecord
from infra.otel_logs.store import LogStore, ReadTimeout
from llm import managed_omlx_binary
from llm.managed_omlx_binary import MANAGED_INSTANCE_ID
from tests.registry_helpers import make_thread
from tools import log_read
from tools.catalog import TOOL_CATALOG, is_reachable
from tools.log_read import MAX_RESPONSE_BYTES, LogReadTool, bounded_response


@pytest.fixture
def threads(isolated_db):
    db = get_db()
    try:
        db.execute(
            "INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
            ("logs-project", "Logs project", "t", "t"),
        )
        db.commit()
        workspace = make_thread(db, prefix="ws-conductor")
        project = make_thread(db, project_id="logs-project", prefix="p-conductor")
        ordinary = make_thread(db, project_id="logs-project", prefix="ordinary")
        assert set_corsia_agent(workspace, db=db)
        assert set_project_conductor("logs-project", project, db=db)
        db.commit()
        return workspace, project, ordinary
    finally:
        db.close()


@pytest.fixture
def store_path(tmp_path, monkeypatch):
    path = tmp_path / "otel_logs.db"
    store = LogStore(path, disk_floor_bytes=0)
    assert store.open()
    now = time.time_ns()
    store.insert(
        [
            CapturedRecord(now - 3_000_000_000, 9, "INFO", "core.turn", "turn started", None, "run", "backend/core/turn.py", 10),
            CapturedRecord(now - 2_000_000_000, 13, "WARNING", "infra.database", "database is locked", None, "w", "backend/infra/database.py", 20),
            CapturedRecord(
                now - 1_000_000_000, 17, "ERROR", "core.turn", "turn failed",
                "Traceback (most recent call last):\n  File x\nKeyError: 'thread'", "run", "backend/core/turn.py", 30,
            ),
        ],
        now,
    )
    store.close()
    monkeypatch.setattr(log_read, "default_store_path", lambda: path)
    return path


async def _call(thread_id: str, **params) -> str:
    return await LogReadTool().execute(_thread_id=thread_id, **params)


@pytest.mark.asyncio
async def test_every_conductor_reads_and_ordinary_threads_are_refused(threads, store_path):
    workspace, project, ordinary = threads
    for conductor in (workspace, project):
        result = json.loads(await _call(conductor))
        assert [r["message"] for r in result["records"]] == ["turn failed", "database is locked"]
    refused = await _call(ordinary)
    assert refused.startswith("Error: not_conductor")
    assert "do not retry" in refused and "host lease" in refused
    assert "database is locked" not in refused


#: The store's deadline in the test below, the cost of one of its steps, and the hang guard the
#: read must stay inside. The guard is several times the deadline, not a millisecond budget: the
#: row count is sized so a read nothing can interrupt runs well past it.
_LOG_DEADLINE_SECONDS = 0.3
_LOG_SLEEP_PER_ROW_SECONDS = 0.02
_LOG_SLOW_ROWS = 1000  # about 20 s of sleeping steps if nothing interrupts the read
_LOG_HANG_GUARD_SECONDS = 10


@pytest.mark.asyncio
async def test_a_log_read_whose_steps_are_slow_stops_near_its_deadline(threads, store_path,
                                                                       monkeypatch):
    """#4049 on the log read: the tool awaiting it stops a read that runs past its deadline.

    The per-step cost is stood in for the way uncached page reads are: this reader runs every
    row through a call that sleeps inside SQLite, where no progress handler runs between rows.
    What the test proves is the tool's half -- it arms the loop's own timer with the store's
    deadline, hands the read a deadline it can interrupt, and answers with its own timeout near
    it. On origin/dev the tool hands the read no deadline, so nothing can stop it and the read
    runs its rows to the end.
    """
    from infra.otel_logs import store as log_store

    monkeypatch.setattr(log_store, "READ_DEADLINE_SECONDS", _LOG_DEADLINE_SECONDS)
    store = LogStore(store_path, disk_floor_bytes=0)
    assert store.open()
    now = time.time_ns()
    store.insert(
        [
            CapturedRecord(now - index * 1_000_000, 17, "ERROR", "core.turn", f"row {index}",
                           None, "run", "backend/core/turn.py", index)
            for index in range(_LOG_SLOW_ROWS)
        ],
        now,
    )
    store.close()

    def slow_records(path, query, deadline=None):
        """A read in which every step costs time inside SQLite, and nothing else does."""
        if deadline is None:  # origin/dev hands the read no deadline to interrupt
            time.sleep(2 * _LOG_HANG_GUARD_SECONDS)
            return []
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25) as db:
            try:
                deadline.hold(db)
                db.create_function(
                    "slow_row", 1,
                    lambda value: (time.sleep(_LOG_SLEEP_PER_ROW_SECONDS), value)[1],
                )
                db.execute("SELECT slow_row(severity_text) AS body FROM log_records").fetchall()
                return []  # an uninterrupted read answers, and the timeout assert below fails
            except sqlite3.OperationalError as exc:
                # The mapping the store's own read makes, so the tool sees its own error type.
                raise ReadTimeout("log read passed its deadline") from exc
            finally:
                deadline.release()

    monkeypatch.setattr(log_read, "read_records", slow_records)
    workspace, _project, _ordinary = threads
    started = time.monotonic()
    answer = await _call(workspace)
    elapsed = time.monotonic() - started

    assert answer.startswith("Error: timeout:"), answer
    assert elapsed < _LOG_HANG_GUARD_SECONDS, (
        f"the read ran {elapsed:.2f}s against a {_LOG_DEADLINE_SECONDS}s deadline"
    )


@pytest.mark.asyncio
async def test_records_carry_the_documented_fields_and_filters(threads, store_path):
    workspace, _project, _ordinary = threads
    result = json.loads(await _call(workspace, min_level="INFO", logger="core.turn"))
    newest, oldest = result["records"]
    assert newest["level"] == "ERROR" and newest["at"] == "backend/core/turn.py:30"
    assert newest["exception"].endswith("KeyError: 'thread'")
    assert newest["time"].endswith("Z")
    assert oldest["message"] == "turn started" and oldest["exception"] is None
    assert result["more_matching"] is False and result["truncated_for_size"] is False
    only = json.loads(await _call(workspace, contains="LOCKED"))
    assert [r["message"] for r in only["records"]] == ["database is locked"]
    limited = json.loads(await _call(workspace, min_level="INFO", limit=1))
    assert len(limited["records"]) == 1 and limited["more_matching"] is True
    assert "until=" in limited["note"]
    past = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat()
    assert json.loads(await _call(workspace, until=past))["records"] == []


@pytest.mark.asyncio
async def test_invalid_arguments_are_actionable(threads, store_path):
    workspace = threads[0]
    assert (await _call(workspace, since="yesterday")).startswith("Error: since must be an ISO 8601")
    assert "earlier than until" in await _call(
        workspace, since="2026-09-28T02:00:00Z", until="2026-09-28T01:00:00Z",
    )
    assert "min_level" in await _call(workspace, min_level="DEBUG")


@pytest.mark.asyncio
async def test_missing_store_reports_capture_state(threads, tmp_path, monkeypatch):
    monkeypatch.setattr(log_read, "default_store_path", lambda: tmp_path / "none.db")
    result = await _call(threads[0])
    assert result.startswith("Error: store_unavailable")


def test_response_is_bounded_and_says_so():
    rows = [
        {
            "ts_ns": 1_000_000_000 * (10_000 - n), "severity_text": "ERROR",
            "logger": "core.turn", "body": "m" * 5_000, "exception": "t" * 5_000,
            "function": "f", "file_path": "backend/core/turn.py", "line": n,
        }
        for n in range(101)
    ]
    text = bounded_response(rows, 100, ["a", "b"], {"state": "on"})
    result = json.loads(text)
    assert len(text.encode("utf-8")) <= MAX_RESPONSE_BYTES
    assert result["truncated_for_size"] is True and result["more_matching"] is True
    assert 0 < len(result["records"]) < 100
    assert len(result["records"][0]["message"]) < 1_600
    assert result["note"].startswith(f"Showing {len(result['records'])} newest")
    assert f"until={result['records'][-1]['time']}" in result["note"]


def test_log_read_is_catalogued_in_the_host_pack():
    entry = TOOL_CATALOG["log_read"]
    assert entry.authority == "coordination-log-read" and not entry.core
    assert "other threads receive a final not_conductor refusal" in entry.summary
    assert is_reachable("log_read")
    description = LogReadTool().description
    assert description.startswith("CORSIA agent and project conductors only.")
    assert "not_conductor" in description and "backend.log" in description


# --- server: a local model server's own log -------------------------------------

#: A made-up word standing where a line carries words that are not a checked value.
MARK = "zebrafish"
_RUN_HERE, _CONNECTED, _REMOVED = "srv-run-here", "srv-connected", "srv-removed"


@pytest.fixture
def servers(threads, tmp_path, monkeypatch):
    """One server CORSIA runs, one the person connected and one removed; returns the log file."""
    db = get_db()
    try:
        for server_id, kind, source, instance, status in (
            (_RUN_HERE, "managed", "corsia", MANAGED_INSTANCE_ID, "online"),
            (_CONNECTED, "external", "manual", "elsewhere", "online"),
            (_REMOVED, "managed", "corsia", "gone", "removed"),
        ):
            db.execute(
                "INSERT INTO network_servers (id,provider,kind,source,instance_id,instance_name,"
                "port,status,last_seen_at,created_at,updated_at) "
                "VALUES (?,'omlx',?,?,?,?,8000,?,'t','t','t')",
                (server_id, kind, source, instance, server_id, status),
            )
        db.commit()
    finally:
        db.close()
    base = tmp_path / "managed"
    (base / "logs").mkdir(parents=True)
    monkeypatch.setattr(managed_omlx_binary, "managed_omlx_paths",
                        lambda: SimpleNamespace(base_path=base))
    monkeypatch.setattr(log_read, "RUNTIME_DIR", tmp_path)
    return base / "logs" / "server.log"


#: Refused requests, each written with the made-up word after the status.
_MARKED_REQUESTS = [("/v1/chat/completions", 422), ("/v1/messages", 400), ("/v1/models", 404)]


@pytest.mark.asyncio
async def test_a_server_read_returns_only_the_checked_parts_of_a_request(threads, servers):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S,000", time.localtime(time.time() - 60))
    servers.write_text("".join(
        f"{stamp} - omlx.server - WARNING - [-] - POST {path} \u2192 {status}: {MARK}\n"
        for path, status in _MARKED_REQUESTS
    ), encoding="utf-8")
    answer = await _call(threads[0], server=_RUN_HERE)
    result = json.loads(answer)
    assert MARK not in answer
    assert len(result["records"]) == len(_MARKED_REQUESTS) and result["left_out"] == {}
    assert result["started_with"] == "not recorded"
    assert set(result["records"][0]) == {"time", "level", "logger", "message"}


@pytest.mark.asyncio
async def test_a_server_read_refusals(threads, servers):
    workspace, project, ordinary = threads
    for conductor in (workspace, project):
        assert json.loads(await _call(conductor, server=_RUN_HERE))["note"]
    for server_id in ("made-up", _REMOVED):
        assert (await _call(workspace, server=server_id)).startswith(
            f"Error: unknown_server: no local model server has the id {server_id}.")
    assert (await _call(workspace, server=_CONNECTED)).startswith("Error: not_run_by_corsia:")
    refused = {await _call(ordinary, server=server_id)
               for server_id in (_RUN_HERE, _CONNECTED, _REMOVED, "made-up")}
    assert refused == {await _call(ordinary)}
