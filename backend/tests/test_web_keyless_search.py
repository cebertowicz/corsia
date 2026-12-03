"""Keyless search routing and helper outcomes."""
from unittest.mock import AsyncMock, Mock

import ddgs
import primp
import pytest
from ddgs.exceptions import DDGSException, TimeoutException

from infra import agent_pool_keyless as helper, agent_pool_route, key_store
from tools import web, web_keyless_search as keyless, web_search_outcome as outcomes
from tools.web import WebSearchTool


@pytest.fixture
def store(isolated_db, tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)


@pytest.mark.asyncio
async def test_brave_key_precedes_ddgs(store, monkeypatch):
    key_store.set_value("web-search", "brave-key")
    brave = AsyncMock(return_value=outcomes.SearchOutcome(outcomes.WORKS, results=[{"title": "Brave"}]))
    search = AsyncMock()
    monkeypatch.setattr(web, "run_search", brave)
    monkeypatch.setattr(web, "keyless_search", search)
    assert "Brave" in await WebSearchTool().execute("query")
    brave.assert_awaited_once_with("brave-key", "query", 5)
    search.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_key_uses_helper_results(store, monkeypatch):
    answer = {"kind": outcomes.WORKS, "reason": None,
              "results": [{"title": "Hit", "url": "https://example.test", "description": "Snippet"}]}
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    child = AsyncMock(return_value=answer)
    monkeypatch.setattr(keyless, "_one_shot", child)
    text = await WebSearchTool().execute("query", count=1)
    assert "1. Hit\n   https://example.test\n   Snippet" in text
    child.assert_awaited_once_with({"query": "query", "count": 1})


def test_helper_uses_all_engines_and_normalizes(monkeypatch):
    search = Mock(return_value=[{"title": "Hit", "href": "https://example.test", "body": "Snippet"}])
    monkeypatch.setattr(ddgs, "DDGS", Mock(return_value=Mock(text=search)))
    answer = helper.run_search("query", 1)
    assert answer["results"] == [{"title": "Hit", "url": "https://example.test", "description": "Snippet"}]
    search.assert_called_once_with("query", max_results=1)


@pytest.mark.parametrize("empty", [[], DDGSException("No results found.")])
def test_empty_result_is_working(monkeypatch, empty):
    search = Mock(side_effect=empty if isinstance(empty, Exception) else None, return_value=[])
    monkeypatch.setattr(ddgs, "DDGS", Mock(return_value=Mock(text=search)))
    answer = helper.run_search("query", 5)
    assert (answer["kind"], answer["results"], search.call_count) == (outcomes.WORKS, [], 1)


@pytest.mark.parametrize("error,reason", [
    (lambda: TimeoutException("timed out"), outcomes.REASON_TIMEOUT),
    (lambda: DDGSException("private error"), outcomes.REASON_PROVIDER),
])
def test_helper_classifies_failures_without_exposing_details(monkeypatch, error, reason):
    monkeypatch.setattr(ddgs, "DDGS", Mock(side_effect=error()))
    answer = helper.run_search("query", 5)
    assert (answer["kind"], answer["reason"]) == (outcomes.FAILED, reason)
    assert "private error" not in repr(answer)


class _RefusedClient:
    error: Exception = ConnectionError("Connection refused (os error 61)")

    def __init__(self, **_):
        pass

    def __getattr__(self, _):
        return lambda *_, **__: None

    def request(self, *_, **__):
        raise self.error


class _SlowClient(_RefusedClient):
    error = primp.TimeoutError("request expired")


@pytest.mark.parametrize("client,reason", [(_RefusedClient, outcomes.REASON_NETWORK),
                                         (_SlowClient, outcomes.REASON_TIMEOUT)])
def test_real_library_classifies_network_failures(monkeypatch, client, reason):
    from ddgs import http_client
    monkeypatch.setattr(http_client.primp, "Client", client)
    answer = helper.run_search("query", 5)
    assert (answer["kind"], answer["reason"]) == (outcomes.FAILED, reason)


def test_real_library_empty_engines(monkeypatch):
    from ddgs.base import BaseSearchEngine
    monkeypatch.setattr(BaseSearchEngine, "search", lambda self, query, **_: [])
    answer = helper.run_search("query", 5)
    assert (answer["kind"], answer["results"]) == (outcomes.WORKS, [])


@pytest.mark.asyncio
async def test_pool_answer_avoids_one_shot(monkeypatch):
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: True)
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **values: values)
    call = AsyncMock(return_value={"kind": outcomes.WORKS, "reason": None, "results": [{"title": "pool"}]})
    child = AsyncMock()
    monkeypatch.setattr(agent_pool_route, "call", call)
    monkeypatch.setattr(keyless, "_one_shot", child)
    assert (await keyless.keyless_search("query", 1)).results == [{"title": "pool"}]
    child.assert_not_awaited()


@pytest.mark.asyncio
async def test_pool_fallback_runs_one_child(monkeypatch):
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: True)
    monkeypatch.setattr(agent_pool_route, "target_payload", lambda **values: values)
    monkeypatch.setattr(agent_pool_route, "call", AsyncMock(return_value=agent_pool_route.FALLBACK))
    child = AsyncMock(return_value={"kind": outcomes.WORKS, "results": []})
    monkeypatch.setattr(keyless, "_one_shot", child)
    assert (await keyless.keyless_search("query")).kind == outcomes.WORKS
    child.assert_awaited_once_with({"query": "query", "count": 5})


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"fallback": "failed"}, {"declined": "failed"}, {}])
async def test_invalid_child_answer_is_provider_failure(monkeypatch, answer):
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    monkeypatch.setattr(keyless, "_one_shot", AsyncMock(return_value=answer))
    result = await keyless.keyless_search("query")
    assert (result.kind, result.reason) == (outcomes.FAILED, outcomes.REASON_PROVIDER)
