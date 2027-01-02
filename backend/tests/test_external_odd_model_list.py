"""A model list in another shape must not end the health sweep or drop a catalog."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from llm import external_provider as ep
from llm import network_discovery as nd
from llm import server_observation
from omlx_provider_fixtures import _patch_httpx, _resp, _Router

_ODD_HOST, _NEXT_HOST = "192.168.1.10", "192.168.1.11"
_GOOD = {"data": [{"id": "b", "max_model_len": 4096}, {"id": "a"}]}
# Bodies that are not a model list.
_NOT_A_LIST = {
    "list": [{"id": "x"}],
    "text": "models",
    "number": 5,
    "data-text": {"data": "abc"},
    "data-object": {"data": {"x": 1}},
    "data-number": {"data": 5},
}
# Bodies that list no usable model.
_NO_MODELS = {
    "null": b"null",
    "empty-list": [],
    "no-data": {"object": "list"},
    "data-null": {"data": None},
    "text-entries": {"data": ["x", "y"]},
    "no-id": {"data": [{"name": "x"}, {"id": ""}, {"id": 7}]},
}


def _reply(body) -> httpx.Response:
    if isinstance(body, bytes):
        return httpx.Response(200, content=body, request=httpx.Request("GET", "http://x/"))
    return _resp(200, body)


def _server(name: str, host: str, *, status: str = "online", declared=()) -> str:
    sid = nd.upsert_server("external", name, name, host, 8000, status,
                           kind="external", dialect="openai")
    nd.set_server_metadata(sid, base_url=f"http://{host}:8000/v1",
                           declared_models=list(declared) or None)
    return sid


def _wire(monkeypatch, odd_body, next_body=_GOOD) -> _Router:
    router = _Router({("GET", _ODD_HOST): _reply(odd_body), ("GET", _NEXT_HOST): _reply(next_body)})
    _patch_httpx(monkeypatch, router)
    monkeypatch.setattr(nd, "_LOADED_BY_SERVER", {})
    return router


def _rows(sid: str) -> dict[str, int]:
    from infra.database import get_db

    found = get_db().execute(
        "SELECT provider_model_id, available FROM models WHERE litellm_model LIKE ?",
        (f"external@{sid}/%",),
    ).fetchall()
    return {row["provider_model_id"].rsplit("/", 1)[-1]: row["available"] for row in found}


# ── the health sweep ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("declared", [(), ("mine",)], ids=["listed-only", "declared"])
@pytest.mark.parametrize("shape", [*_NOT_A_LIST, *_NO_MODELS])
def test_an_odd_list_leaves_its_server_online_and_the_next_one_checked(
    isolated_db, monkeypatch, shape: str, declared: tuple,
) -> None:
    _wire(monkeypatch, {**_NOT_A_LIST, **_NO_MODELS}[shape])
    odd = _server("a-odd", _ODD_HOST, declared=declared)
    after = _server("b-next", _NEXT_HOST, status="offline")
    nd._LOADED_BY_SERVER[odd] = {"stale"}

    async def run():
        await nd._sweep_all_servers()
        await asyncio.gather(*server_observation._PENDING)

    asyncio.run(run())
    assert nd.get_server(odd)["status"] == "online"
    assert nd.get_loaded_model_ids(odd) == set(declared)
    assert nd.get_server(after)["status"] == "online"
    assert nd.get_loaded_model_ids(after) == {"a", "b"}


def test_one_server_failing_unexpectedly_does_not_end_the_pass(
    isolated_db, monkeypatch, caplog,
) -> None:
    router = _Router({("GET", _NEXT_HOST): _reply(_GOOD)})

    def handler(request):
        if request.url.host == _ODD_HOST:
            raise RuntimeError("unexpected boom")
        return router(request)

    _patch_httpx(monkeypatch, handler)
    odd = _server("a-odd", _ODD_HOST)
    after = _server("b-next", _NEXT_HOST, status="offline")

    async def run():
        await nd._sweep_all_servers()
        await asyncio.gather(*server_observation._PENDING)

    with caplog.at_level(logging.WARNING, logger=nd.log.name):
        asyncio.run(run())
    assert nd.get_server(after)["status"] == "online"
    assert any(odd in r.getMessage() and "unexpected boom" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_cancellation_still_ends_the_pass(isolated_db, monkeypatch) -> None:
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.host)
        raise asyncio.CancelledError

    _patch_httpx(monkeypatch, handler)
    _server("a-odd", _ODD_HOST)
    _server("b-next", _NEXT_HOST)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(nd._sweep_all_servers())
    assert asked == [_ODD_HOST]


# ── discovery ────────────────────────────────────────────────────────────────

def _fetch() -> dict:
    return asyncio.run(ep.fetch_external_models(f"http://{_ODD_HOST}:8000/v1", "openai", None))


@pytest.mark.parametrize("shape", _NOT_A_LIST)
def test_fetch_refuses_a_body_that_is_not_a_model_list(monkeypatch, shape: str) -> None:
    _wire(monkeypatch, _NOT_A_LIST[shape])
    with pytest.raises(ValueError, match="not a model list"):
        _fetch()


@pytest.mark.parametrize("shape", _NO_MODELS)
def test_fetch_reads_no_models(monkeypatch, shape: str) -> None:
    _wire(monkeypatch, _NO_MODELS[shape])
    assert _fetch() == {}


def test_fetch_keeps_order_and_windows_and_skips_odd_entries(monkeypatch) -> None:
    _wire(monkeypatch, {"data": ["x", *_GOOD["data"], {"id": 7}]})
    assert list(_fetch().items()) == [("b", 4096), ("a", None)]


def _discovered(monkeypatch) -> tuple[str, _Router]:
    router = _wire(monkeypatch, _GOOD)
    sid = _server("a-odd", _ODD_HOST)
    assert asyncio.run(ep.discover_external_models(sid))["ok"] is True
    assert _rows(sid) == {"a": 1, "b": 1}
    return sid, router


@pytest.mark.parametrize("shape", _NOT_A_LIST)
def test_discovery_keeps_every_row_when_the_body_is_not_a_list(
    isolated_db, monkeypatch, shape: str,
) -> None:
    sid, router = _discovered(monkeypatch)
    router.routes[("GET", _ODD_HOST)] = _reply(_NOT_A_LIST[shape])
    result = asyncio.run(ep.discover_external_models(sid))
    assert (result["ok"], _rows(sid)) == (False, {"a": 1, "b": 1})
    assert result["error"].startswith("Connection failed")


@pytest.mark.parametrize("shape", _NO_MODELS)
def test_discovery_of_a_list_with_no_models_withdraws_the_rows(
    isolated_db, monkeypatch, shape: str,
) -> None:
    sid, router = _discovered(monkeypatch)
    router.routes[("GET", _ODD_HOST)] = _reply(_NO_MODELS[shape])
    result = asyncio.run(ep.discover_external_models(sid))
    assert (result["ok"], _rows(sid)) == (True, {})


# ── turning the endpoint on ──────────────────────────────────────────────────

def test_turning_on_an_odd_endpoint_rediscovers_and_keeps_its_rows(
    isolated_db, monkeypatch,
) -> None:
    sid, router = _discovered(monkeypatch)
    nd.set_server_enabled(sid, False)
    nd.set_server_enabled(sid, True)
    router.routes[("GET", _ODD_HOST)] = _reply(_NOT_A_LIST["list"])
    router.calls.clear()

    async def run():
        row = await nd.sweep_now(nd.get_server(sid))
        await asyncio.gather(*server_observation._PENDING)
        return row

    assert asyncio.run(run())["status"] == "online"
    # Once by the sweep, once by the discovery it scheduled.
    assert len([c for c in router.calls if c[1].endswith("/models")]) == 2
    assert nd.get_server_metadata(sid)["discovery"]["error"].startswith("Connection failed")
    assert _rows(sid) == {"a": 0, "b": 0}
