"""oMLX on another computer: give, replace or remove its API key, and the row says why it is down.

Every value here is synthetic. The fake server answers by the Authorization header it receives.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from infra.key_store_servers import resolve_server

GOOD = "disposable-omlx-key-0001"
OTHER = "disposable-omlx-key-0002"


class FakeOmlx:
    """A server that wants ``required`` (None: no key needed) on every surface."""

    def __init__(self, required: str | None = None):
        self.required = required
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=request)
        sent = request.headers.get("authorization", "")
        if self.required is not None and sent != f"Bearer {self.required}":
            return httpx.Response(401, request=request)
        url = str(request.url)
        if url.endswith("/api/status"):
            return httpx.Response(200, json={"status": "ok", "loaded_models": []}, request=request)
        if url.endswith("/health"):
            return httpx.Response(200, json={"status": "ok"}, request=request)
        return httpx.Response(200, json={"data": []}, request=request)


@pytest.fixture
def api(isolated_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.network_servers import router
    from infra.auth import require_user
    from llm import network_discovery as nd, server_observation as obs
    from omlx_provider_fixtures import _patch_httpx

    server = FakeOmlx()
    _patch_httpx(monkeypatch, server)

    async def discovered(_server_id):
        return None

    monkeypatch.setattr(nd, "discover_and_notify", discovered)
    monkeypatch.setattr(nd, "_notify_models_changed_safe", lambda: None)
    obs._KEY_REFUSAL.clear()
    caller = {"id": "u-test", "name": "u-test", "token_kind": "session"}
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: caller
    with TestClient(app, raise_server_exceptions=False) as client:
        yield SimpleNamespace(client=client, caller=caller, server=server, path=isolated_db)
    obs._KEY_REFUSAL.clear()


def _add(api, key: str | None = None) -> str:
    body = {"name": "Studio", "hostname": "192.168.1.20", "port": 5200}
    if key:
        body["api_key"] = key
    response = api.client.post("/api/settings/network-servers", json=body)
    assert response.status_code == 200, response.text
    return response.json()["server_id"]


def _row(api, server_id: str) -> dict:
    servers = api.client.get("/api/settings/network-servers").json()["servers"]
    return next(s for s in servers if s["id"] == server_id)


def _sweep(server_id: str) -> None:
    import asyncio

    from llm import network_discovery as nd

    async def run():
        async with httpx.AsyncClient() as client:
            await nd._sweep_one(client, nd.get_server(server_id))

    asyncio.run(run())


def test_a_server_that_starts_requiring_a_key_is_named_not_just_offline(api):
    server_id = _add(api)
    api.server.required = GOOD
    _sweep(server_id)

    row = _row(api, server_id)
    assert row["status"] == "offline"
    assert row["key_problem"] == "needed"


def test_a_refused_saved_key_is_told_apart_from_a_missing_one(api):
    server_id = _add(api, GOOD)
    api.server.required = OTHER
    _sweep(server_id)

    assert _row(api, server_id)["key_problem"] == "refused"


def test_an_unreachable_server_has_no_key_problem(api):
    server_id = _add(api)

    api.server.required = GOOD
    _sweep(server_id)
    assert _row(api, server_id)["key_problem"] == "needed"
    api.server.down = True
    _sweep(server_id)
    row = _row(api, server_id)
    assert row["status"] == "offline" and row["key_problem"] is None


def test_turning_a_refusing_server_off_drops_its_key_problem(api):
    server_id = _add(api)
    api.server.required = GOOD
    _sweep(server_id)
    assert _row(api, server_id)["key_problem"] == "needed"

    assert api.client.put(f"/api/settings/network-servers/{server_id}/enabled", json={"enabled": False}).status_code == 200
    row = _row(api, server_id)
    assert row["status"] == "disabled" and row["key_problem"] is None

    # A sweep that was already running when the server went off notes its refusal afterwards: the row still reads as off.
    from llm.server_observation import set_key_refusal

    set_key_refusal(server_id, "needed")
    assert _row(api, server_id)["key_problem"] is None


def test_a_key_change_on_a_server_turned_off_stores_the_key_and_keeps_it_off(api):
    from llm import network_discovery as nd
    from llm import server_observation as obs

    server_id = _add(api)
    api.server.required = GOOD
    assert api.client.put(f"/api/settings/network-servers/{server_id}/enabled", json={"enabled": False}).status_code == 200

    saved = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": GOOD})
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "disabled"
    assert resolve_server(server_id) == GOOD

    deleted = api.client.put(f"/api/settings/network-servers/{server_id}", json={"clear_key": True})
    assert deleted.status_code == 200 and deleted.json()["status"] == "disabled"
    # Nothing was probed: no refusal noted, no loaded models recorded, the row still reads as off.
    assert server_id not in obs._KEY_REFUSAL
    assert server_id not in nd._LOADED_BY_SERVER
    row = _row(api, server_id)
    assert row["status"] == "disabled" and row["key_problem"] is None


def test_only_a_refused_key_is_counted_as_rejected(api, monkeypatch):
    from infra import product_events

    events: list[str] = []
    monkeypatch.setattr(product_events, "emit_product_event", lambda _area, name, **_k: events.append(name))
    server_id = _add(api, GOOD)
    api.server.required = GOOD

    assert api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": OTHER}).status_code == 400
    assert events == ["key_rejected"]

    api.server.down = True
    unreachable = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": OTHER})
    assert unreachable.status_code == 400 and unreachable.json()["detail"].startswith("Couldn’t reach")
    assert events == ["key_rejected"]


def test_a_removed_server_takes_no_key(api):
    from llm import network_discovery as nd

    server_id = _add(api)
    assert nd.remove_server(server_id)
    response = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": GOOD})
    assert response.status_code == 404
    assert resolve_server(server_id) is None


def test_adding_a_key_to_an_existing_server_stores_it_and_brings_it_online(api):
    server_id = _add(api)
    api.server.required = GOOD
    _sweep(server_id)

    response = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": GOOD})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "online"
    assert resolve_server(server_id) == GOOD
    row = _row(api, server_id)
    assert row["has_key"] is True and row["key_problem"] is None
    assert GOOD not in response.text and GOOD not in str(row)


def test_replacing_the_key_works_and_a_wrong_new_key_changes_nothing(api):
    server_id = _add(api, GOOD)
    api.server.required = OTHER

    wrong = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": "not-the-key-9999"})
    assert wrong.status_code == 400
    assert wrong.json()["detail"] == "Couldn’t sign in with that API key. Check the key and try again."
    assert resolve_server(server_id) == GOOD

    right = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": OTHER})
    assert right.status_code == 200 and right.json()["status"] == "online"
    assert resolve_server(server_id) == OTHER


def test_removing_the_key_clears_it_and_the_row_then_says_a_key_is_needed(api):
    server_id = _add(api, GOOD)
    api.server.required = GOOD

    response = api.client.put(f"/api/settings/network-servers/{server_id}", json={"clear_key": True})

    assert response.status_code == 200, response.text
    assert resolve_server(server_id) is None
    row = _row(api, server_id)
    assert row["has_key"] is False and row["key_problem"] == "needed"


def test_a_key_change_is_for_a_person_only(api):
    server_id = _add(api)
    api.caller["token_kind"] = "api"

    for body in ({"api_key": GOOD}, {"clear_key": True}):
        response = api.client.put(f"/api/settings/network-servers/{server_id}", json=body)
        assert response.status_code == 403
    assert resolve_server(server_id) is None


def test_a_key_change_needs_one_of_key_or_clear(api):
    server_id = _add(api)
    for body in ({}, {"api_key": GOOD, "clear_key": True}):
        assert api.client.put(f"/api/settings/network-servers/{server_id}", json=body).status_code == 400


def test_corsia_own_omlx_takes_no_key_change_and_shows_no_key_problem(api, monkeypatch):
    server_id = _add(api, GOOD)
    from llm import local_sources

    monkeypatch.setattr(local_sources, "is_corsia_managed_server", lambda server: server["id"] == server_id)
    from api import network_servers

    monkeypatch.setattr(network_servers, "corsia_omlx_server", local_sources.corsia_omlx_server)
    response = api.client.put(f"/api/settings/network-servers/{server_id}", json={"api_key": OTHER})
    assert response.status_code == 400
    assert resolve_server(server_id) == GOOD

    api.server.required = OTHER
    _sweep(server_id)
    assert _row(api, server_id)["key_problem"] is None


def test_an_external_endpoint_still_needs_its_base_url(api):
    with closing(sqlite3.connect(str(api.path))) as db:
        db.execute(
            "INSERT INTO network_servers (id, provider, kind, instance_id, instance_name, port, status, source,"
            " last_seen_at, created_at, updated_at) VALUES ('ns-ext', 'external', 'external', 'h:1', 'E', 1,"
            " 'online', 'manual', 'n', 'n', 'n')")
        db.commit()
    response = api.client.put("/api/settings/network-servers/ns-ext", json={"api_key": GOOD})
    assert response.status_code == 422
