"""The catalog reports each local seat's busy counts: agents hold no key, so CORSIA reads for them.

The reading is the health sweep's own ``/api/status`` pass, so these tests drive the real sweep
over a mocked transport and then read the catalog as an agent reads it.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

MANAGED = "127.0.0.1"
UNREACHABLE = "192.0.2.7"


def _row(server_id: str, *, name: str, local: bool = True, provider: str = "omlx") -> dict:
    return {
        "id": f"omlx@{server_id}/m1",
        "litellm_model": f"{provider}@{server_id}/m1",
        "provider": provider,
        "is_local": local,
        "server_name": name,
    }


def _catalog(monkeypatch, *rows: dict) -> dict:
    """The real projection over these rows, with the status rows it reads replaced."""
    import llm.model_status as model_status
    from llm.model_catalog_projection import model_catalog_projection

    monkeypatch.setattr(model_status, "get_model_status_rows", lambda: list(rows))
    return model_catalog_projection([])


def _server(server_id: str, host: str, *, port: int = 5200) -> str:
    from llm import network_discovery as nd

    return nd.upsert_server("omlx", server_id, server_id, host, port, "online", kind="managed")


def _sweep(server_ids: list[str], handler) -> None:
    """One sweep pass over these servers with one mocked transport."""
    from llm import network_discovery as nd

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for server_id in server_ids:
                await nd._sweep_managed(client, nd.get_server(server_id))

    asyncio.run(run())


def test_a_swept_seat_reports_its_counts_on_the_catalog(isolated_db, monkeypatch):
    server_id = _server("seat-a", MANAGED)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, json={
            "status": "ok", "loaded_models": ["m1"], "active_requests": 2, "waiting_requests": 1,
        })

    _sweep([server_id], handler)

    load = _catalog(monkeypatch, _row(server_id, name="Managed seat"))["local_server_load"]
    entry = load[server_id]
    assert (entry["active_requests"], entry["waiting_requests"]) == (2, 1)
    assert entry["server_name"] == "Managed seat"
    assert entry["read_at"].endswith("+00:00") or entry["read_at"].endswith("Z")


def test_a_seat_that_refuses_its_key_is_recorded_unreadable(isolated_db):
    """What a pass over a refusing seat leaves behind is this reading, not a catalog entry.

    The refusal takes the seat offline, and going offline withdraws its models from the catalog,
    so no row names it and the catalog reports nothing for it.
    """
    from llm import server_observation

    server_id = _server("seat-a", MANAGED)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, request=request, json={"error": "key required"})

    _sweep([server_id], handler)

    entry = server_observation.server_load(server_id)
    assert entry["state"] == "unreadable"
    assert "active_requests" not in entry and "waiting_requests" not in entry
    assert entry["read_at"]


def test_a_reading_without_both_counts_is_unreadable(isolated_db, monkeypatch):
    server_id = _server("seat-a", MANAGED)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, json={
            "status": "ok", "loaded_models": ["m1"], "active_requests": 0,
        })

    _sweep([server_id], handler)

    entry = _catalog(monkeypatch, _row(server_id, name="Managed seat"))["local_server_load"][server_id]
    assert entry["state"] == "unreadable"


def test_one_unreachable_seat_leaves_the_reachable_one_reporting(isolated_db, monkeypatch):
    """A seat no address answers for reports nothing on the catalog; the healthy one still does."""
    from llm import server_observation

    down, up = _server("seat-down", UNREACHABLE, port=5200), _server("seat-up", MANAGED, port=5201)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == UNREACHABLE:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, request=request, json={
            "status": "ok", "loaded_models": ["m1"], "active_requests": 4, "waiting_requests": 0,
        })

    _sweep([down, up], handler)

    load = _catalog(monkeypatch, _row(up, name="Up seat"))["local_server_load"]
    assert (load[up]["active_requests"], load[up]["waiting_requests"]) == (4, 0)
    # The unreachable seat is offline, so no row names it; its pass left this reading behind.
    assert server_observation.server_load(down)["state"] == "unreadable"


def test_a_seat_no_sweep_has_read_is_unreadable_and_carries_no_read_time(monkeypatch):
    load = _catalog(monkeypatch, _row("seat-new", name="Never swept"))["local_server_load"]

    assert load["seat-new"] == {"server_name": "Never swept", "state": "unreadable"}


def test_only_omlx_seats_are_listed_and_each_once(monkeypatch):
    load = _catalog(
        monkeypatch,
        _row("seat-a", name="Managed seat"),
        _row("seat-a", name="Managed seat"),
        # A seat on the person's LAN reads no differently to an agent, which holds no key either way.
        {"id": "omlx@seat-lan/m1", "litellm_model": "omlx@seat-lan/m1", "provider": "omlx",
         "is_local": False, "server_name": "LAN seat"},
        {"id": "external@lan/m1", "litellm_model": "external@lan/m1", "provider": "external",
         "is_local": True, "server_name": "LAN seat"},
        {"id": "claude-code/sonnet", "litellm_model": "claude-code/sonnet",
         "provider": "claude-code", "is_local": False, "server_name": ""},
    )["local_server_load"]

    assert sorted(load) == ["seat-a", "seat-lan"]


def test_the_catalog_read_itself_holds_no_network(monkeypatch):
    """The catalog serves request paths, so a seat's busyness is read off them, never on them."""
    from llm import server_observation

    def _no_network(*_args, **_kwargs):
        raise AssertionError("the catalog read reached the network")

    monkeypatch.setattr(httpx.AsyncClient, "get", _no_network)
    server_observation.record_load("seat-a", {"active_requests": 1, "waiting_requests": 0})

    load = _catalog(monkeypatch, _row("seat-a", name="Managed seat"))["local_server_load"]

    assert (load["seat-a"]["active_requests"], load["seat-a"]["waiting_requests"]) == (1, 0)


def test_a_turning_a_seat_off_drops_its_reading(isolated_db):
    from llm import network_discovery as nd
    from llm import server_observation

    server_id = _server("seat-a", MANAGED)
    server_observation.record_load(server_id, {"active_requests": 1, "waiting_requests": 0})

    nd.set_server_enabled(server_id, False)

    assert server_observation.server_load(server_id) is None


@pytest.mark.parametrize("turn_off", ["disable", "remove"])
def test_a_pass_that_began_before_the_seat_went_away_writes_nothing(isolated_db, turn_off):
    """A sweep already in flight when a seat is turned off or removed puts nothing back.

    Its pass captured the generation before it probed, so writing after the disable or removal
    would restore the reading and the key refusal that step had just dropped.
    """
    from llm import network_discovery as nd
    from llm import server_observation

    server_id = _server("seat-a", MANAGED)
    generation = server_observation.observation_generation(server_id)

    if turn_off == "disable":
        nd.set_server_enabled(server_id, False)
    else:
        nd.remove_server(server_id)
    server_observation.record_load(server_id, {"active_requests": 1, "waiting_requests": 0},
                                   generation=generation)
    server_observation.set_key_refusal(server_id, "needed", generation=generation)

    assert server_observation.server_load(server_id) is None
    assert server_observation.key_refusal(server_id) is None


def test_a_pass_of_the_current_generation_still_reports(isolated_db):
    """The guard drops only a stale pass: the seat's own current pass still writes both."""
    from llm import server_observation

    server_id = _server("seat-a", MANAGED)
    generation = server_observation.observation_generation(server_id)

    server_observation.record_load(server_id, {"active_requests": 2, "waiting_requests": 1},
                                   generation=generation)
    server_observation.set_key_refusal(server_id, "needed", generation=generation)

    assert server_observation.server_load(server_id)["active_requests"] == 2
    assert server_observation.key_refusal(server_id) == "needed"


@pytest.mark.parametrize("payload,counts", [
    ({"active_requests": 0, "waiting_requests": 3}, (0, 3)),
    ({"active_requests": 5, "waiting_requests": 0}, (5, 0)),
    ({}, None),
    ({"active_requests": 1}, None),
    ({"waiting_requests": 1}, None),
])
def test_both_counts_or_neither(payload, counts):
    from llm.providers.omlx_public_probe import status_queue_counts

    assert status_queue_counts(payload) == counts
