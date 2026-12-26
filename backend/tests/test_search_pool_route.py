"""Pool route is chosen before dispatch and respects the actual frame budget."""
import json

import pytest

from infra import agent_pool, search_pool_route
from tools.query_search import SearchHistoryTool


def payload(query="needle", limit=20):
    return {"db_path": "/tmp/test.db", "workspace": "/tmp/w", "state_root": "/tmp/s",
            "reader_thread_id": None, "query": query, "thread_id": None,
            "sender": None, "limit": limit}


def test_startup_selects_bulk_for_each_core_ceiling(monkeypatch):
    monkeypatch.setattr(search_pool_route, "_use_pool", True)
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 1)
    search_pool_route.configure()
    assert not search_pool_route.eligible(payload(), "a", "t")[0]
    monkeypatch.setattr(agent_pool, "core_ceiling", lambda: 2)
    assert not search_pool_route.eligible(payload(), "a", "t")[0]
    search_pool_route.configure()
    assert not search_pool_route.eligible(payload(), "a", "t")[0]


def test_frame_budget_and_input_size(monkeypatch):
    monkeypatch.setattr(search_pool_route, "_use_pool", True)
    identity = {"call_id": "0" * 32, "agent_id": "a", "thread_id": "t"}
    empty = {"version": 1, "type": "result", "identity": identity,
             "payload": {"refused": False, "notice": False, "matches": []}}
    envelope = len(json.dumps(empty, separators=(",", ":")).encode())
    max_limit = (agent_pool.MAX_FRAME - envelope) // 83
    assert search_pool_route.eligible(payload(limit=max_limit), "a", "t")[0]
    assert not search_pool_route.eligible(payload(limit=max_limit + 1), "a", "t")[0]
    assert not search_pool_route.eligible(payload(limit=-1), "a", "t")[0]
    allowed, size, reason = search_pool_route.eligible(payload(query="x" * agent_pool.MAX_FRAME), "a", "t")
    assert not allowed and size > agent_pool.MAX_FRAME and reason == "request too large"


@pytest.mark.asyncio
async def test_oversized_query_runs_bulk_without_dispatch(isolated_db, monkeypatch):
    monkeypatch.setattr(search_pool_route, "_use_pool", True)
    monkeypatch.setattr(agent_pool, "start", lambda **_: pytest.fail("oversized request dispatched"))
    query = "x" * agent_pool.MAX_FRAME
    result = await SearchHistoryTool().execute(query)
    assert result.splitlines()[0] == f"No messages found matching '{query}'"
