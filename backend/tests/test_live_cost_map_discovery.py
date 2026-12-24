"""Startup refresh and provider discovery share one cost-map result."""

import asyncio
import json
from importlib.resources import files

import httpx
import litellm
import pytest

from infra.database import get_db
from llm import catalog_cloud, live_cost_map


@pytest.mark.asyncio
async def test_bundled_map_refresh_uses_real_litellm_functions(monkeypatch):
    backup = json.loads(files("litellm").joinpath("model_prices_and_context_window_backup.json").read_text())
    model = next(key for key, value in backup.items() if value.get("litellm_provider") == "openai")
    original = litellm.model_cost
    monkeypatch.setattr(litellm, "model_cost", original)
    monkeypatch.setattr(
        litellm, "open_ai_chat_completion_models", set(litellm.open_ai_chat_completion_models) - {model},
    )
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=backup, request=request))
    monkeypatch.setattr(live_cost_map.httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))

    await live_cost_map._refresh()

    assert litellm.model_cost is not original
    assert model in litellm.model_cost
    assert model in litellm.open_ai_chat_completion_models


@pytest.mark.asyncio
async def test_a_malformed_map_keeps_the_bundled_map_and_releases_waiters(monkeypatch, caplog):
    backup = json.loads(files("litellm").joinpath("model_prices_and_context_window_backup.json").read_text())
    bundled = litellm.model_cost
    monkeypatch.setattr(litellm, "model_cost", bundled)
    client = httpx.AsyncClient
    payload = {**backup, "broken": "not an entry"}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload, request=request))
    monkeypatch.setattr(live_cost_map.httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))

    live_cost_map.start_refresh()
    await live_cost_map.wait_for_refresh()

    assert litellm.model_cost is bundled
    assert any("refresh broke" in record.message and record.exc_info for record in caplog.records)


@pytest.mark.asyncio
async def test_a_stalled_fetch_keeps_the_bundled_map_and_releases_waiters(monkeypatch, caplog):
    bundled = litellm.model_cost
    monkeypatch.setattr(litellm, "model_cost", bundled)
    monkeypatch.setattr(live_cost_map, "_REFRESH_TIMEOUT", 0.01)

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get(self, _url):
            await asyncio.Event().wait()

    monkeypatch.setattr(live_cost_map.httpx, "AsyncClient", Client)

    live_cost_map.start_refresh()
    await asyncio.wait_for(live_cost_map.wait_for_refresh(), timeout=5)

    assert litellm.model_cost is bundled
    assert any("cost map refresh failed" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_pending_refresh_makes_unbundled_anthropic_model_discoverable(monkeypatch, isolated_db):
    entered = asyncio.Event()
    release = asyncio.Event()
    model = "claude-opus-5-5"
    old_map = {}
    new_map = {model: {"max_input_tokens": 1000000, "input_cost_per_token": 0.000005}}
    monkeypatch.setattr(litellm, "model_cost", old_map)
    monkeypatch.setattr(litellm, "add_known_models", lambda **_kw: None)
    monkeypatch.setattr(live_cost_map, "_invalidate_model_cost_lowercase_map", lambda: None)
    monkeypatch.setattr(live_cost_map.GetModelCostMap, "_get_backup_model_count", lambda: 0)
    monkeypatch.setattr(live_cost_map.GetModelCostMap, "validate_model_cost_map", lambda *_a: True)
    monkeypatch.setattr("llm.hosted_catalog.cloud_models.reasoning_shape_for", lambda *_a: None)
    monkeypatch.setattr("infra.state.ws.notify_models_changed", lambda: None)

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get(self, url):
            entered.set()
            await release.wait()
            return httpx.Response(200, json=new_map, request=httpx.Request("GET", url))

    monkeypatch.setattr(live_cost_map.httpx, "AsyncClient", Client)
    live_cost_map.start_refresh()
    await entered.wait()
    assert litellm.model_cost is old_map
    discovery = asyncio.create_task(catalog_cloud.discover_cloud_models("anthropic", "test-key"))
    await asyncio.sleep(0)
    assert not discovery.done()
    release.set()
    result = await discovery
    assert litellm.model_cost == new_map
    assert result["models"][0]["id"] == model
    assert result["models"][0]["context_window"] == 1000000
    assert result["models"][0]["input_cost_per_1m"] == 5


@pytest.mark.asyncio
async def test_failed_refresh_preserves_missing_stored_model_and_skips_dated_ids(
    monkeypatch, isolated_db, caplog,
):
    model = "claude-sonnet-5-5"
    dated = "claude-sonnet-4-5-20250929"
    bundled = {dated: {"max_input_tokens": 200000}}
    monkeypatch.setattr(litellm, "model_cost", bundled)
    monkeypatch.setattr("llm.hosted_catalog.cloud_models.reasoning_shape_for", lambda *_a: None)
    monkeypatch.setattr("infra.state.ws.notify_models_changed", lambda: None)
    catalog_cloud._persist_cloud_models("anthropic", [{
        "provider_model_id": model, "litellm_model": f"anthropic/{model}",
        "display_name": model, "featured": True, "input_cost_per_1m": 3,
        "output_cost_per_1m": 15, "context_window": 500000,
        "max_output_tokens": 16000, "supports_vision": True,
        "supports_tools": True, "supports_reasoning": False,
    }], "before")

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get(self, _url):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(live_cost_map.httpx, "AsyncClient", Client)
    live_cost_map.start_refresh()
    result = await catalog_cloud.discover_cloud_models("anthropic", "test-key")
    assert result["ok"] and result["models"] == []
    assert litellm.model_cost is bundled
    rows = get_db().execute(
        "SELECT provider_model_id, context_window, metadata_json FROM models "
        "WHERE provider = ? AND provider_model_id IN (?, ?)",
        ("anthropic", model, dated),
    ).fetchall()
    assert len(rows) == 1 and rows[0]["provider_model_id"] == model
    assert rows[0]["context_window"] == 500000
    metadata = json.loads(rows[0]["metadata_json"])
    assert metadata["input_cost_per_1m"] == 3
    assert metadata["output_cost_per_1m"] == 15
    assert sum("cost map refresh failed" in r.message for r in caplog.records) == 1


_KNOWN_FACTS = {
    "input_cost_per_1m": 2, "output_cost_per_1m": 10, "context_window": 922000,
    "supports_vision": True, "supports_tools": False, "supports_reasoning": True,
}


async def _discover_openai_with_map(monkeypatch, cost_map, *model_ids):
    """Run OpenAI discovery while the cost map holds exactly ``cost_map``."""
    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get(self, url, **_kwargs):
            return httpx.Response(
                200, json={"data": [{"id": m, "created": 0} for m in model_ids]},
                request=httpx.Request("GET", url),
            )

    async def refreshed():
        pass

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(live_cost_map, "wait_for_refresh", refreshed)
    monkeypatch.setattr(litellm, "model_cost", cost_map)
    monkeypatch.setattr("llm.hosted_catalog.cloud_models.reasoning_shape_for", lambda *_a: None)
    monkeypatch.setattr("infra.state.ws.notify_models_changed", lambda: None)
    result = await catalog_cloud.discover_cloud_models("openai", "test-key")
    assert result["ok"]
    return {model["id"]: model for model in result["models"]}


def _seed_known_openai_model(model):
    catalog_cloud._persist_cloud_models("openai", [{
        "provider_model_id": model, "litellm_model": f"openai/{model}",
        "display_name": model, "featured": True, **_KNOWN_FACTS,
    }], "before")


def _stored_facts(model):
    row = get_db().execute(
        "SELECT * FROM models WHERE provider = 'openai' AND provider_model_id = ?", (model,),
    ).fetchone()
    metadata = json.loads(row["metadata_json"])
    return {
        "input_cost_per_1m": metadata["input_cost_per_1m"],
        "output_cost_per_1m": metadata["output_cost_per_1m"],
        "context_window": row["context_window"],
        "supports_vision": bool(row["supports_vision"]),
        "supports_tools": bool(row["supports_tools"]),
        "supports_reasoning": bool(row["supports_reasoning"]),
    }


@pytest.mark.asyncio
async def test_model_missing_from_the_cost_map_keeps_its_stored_facts(monkeypatch, isolated_db):
    _seed_known_openai_model("gpt-probe")
    found = await _discover_openai_with_map(monkeypatch, {}, "gpt-probe", "gpt-probe-new")
    assert _stored_facts("gpt-probe") == _KNOWN_FACTS
    assert {key: found["gpt-probe"][key] for key in _KNOWN_FACTS} == _KNOWN_FACTS
    # A model nothing is known about still gets the defaults it always got.
    assert _stored_facts("gpt-probe-new") == {
        "input_cost_per_1m": 0, "output_cost_per_1m": 0, "context_window": None,
        "supports_vision": False, "supports_tools": True, "supports_reasoning": False,
    }


@pytest.mark.asyncio
async def test_cost_map_entry_replaces_only_the_facts_it_gives(monkeypatch, isolated_db):
    _seed_known_openai_model("gpt-probe")
    entry = {"input_cost_per_token": 0.0, "supports_function_calling": True}
    await _discover_openai_with_map(monkeypatch, {"gpt-probe": entry}, "gpt-probe")
    # A real zero price is a price; the output price and window it omits are kept.
    # An entry that omits a capability says the model lacks it.
    assert _stored_facts("gpt-probe") == {
        "input_cost_per_1m": 0, "output_cost_per_1m": 10, "context_window": 922000,
        "supports_vision": False, "supports_tools": True, "supports_reasoning": False,
    }


def _latest_names_map():
    numbered = {"max_input_tokens": 1000000, "max_output_tokens": 128000, "input_cost_per_token": 5e-6}
    return {
        "claude-opus-5-6": numbered,
        "claude-opus-latest": {"alias_of": "claude-opus-5-6"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_by_earlier_version", [False, True])
async def test_a_second_name_in_the_price_list_is_not_offered_as_a_model(
    monkeypatch, isolated_db, saved_by_earlier_version,
):
    """An ``alias_of`` entry has no window or price of its own, so its row could never start."""
    from llm.catalog import list_models

    async def refreshed():
        return None

    monkeypatch.setattr(litellm, "model_cost", _latest_names_map())
    monkeypatch.setattr("llm.live_cost_map.wait_for_refresh", refreshed)
    monkeypatch.setattr("llm.hosted_catalog.cloud_models.reasoning_shape_for", lambda *_a: None)
    monkeypatch.setattr("infra.state.ws.notify_models_changed", lambda: None)
    if saved_by_earlier_version:
        catalog_cloud._persist_cloud_models("anthropic", [{
            "provider_model_id": "claude-opus-latest", "litellm_model": "anthropic/claude-opus-latest",
            "display_name": "Claude Opus Latest", "featured": True,
        }], "before")

    result = await catalog_cloud.discover_cloud_models("anthropic", "test-key")

    assert [model["id"] for model in result["models"]] == ["claude-opus-5-6"]
    offered = list_models(include_disabled=False, include_unavailable=False, provider="anthropic")
    windows = {row["provider_model_id"]: row["context_window"] for row in offered}
    assert windows["claude-opus-5-6"] == 1000000
    assert "claude-opus-latest" not in windows
    assert all(windows.values())
