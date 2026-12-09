"""Turning one oMLX server off withdraws only that server's models."""

from __future__ import annotations

import json


def _server(name: str, host: str) -> str:
    from llm import network_discovery as discovery

    return discovery.upsert_server(
        provider="omlx", instance_id=f"{host}:8000", instance_name=name,
        host=host, port=8000, status="online", kind="managed", source="manual",
    )


def _discover(server_id: str, model: str) -> None:
    from infra.database import get_db
    from llm.catalog_network_models import _upsert_network_model

    db = get_db()
    _upsert_network_model(db, "omlx", {
        "provider_model_id": model, "litellm_model": f"omlx@{server_id}/{model}",
        "display_name": model, "description": None, "context_window": 32768,
        "supports_vision": 0, "supports_reasoning": 0, "metadata_json": json.dumps({}),
    }, "now")
    db.commit()
    db.close()


def _available(server_id: str, model: str) -> bool:
    from llm import catalog

    return bool(catalog.get_model_by_litellm(f"omlx@{server_id}/{model}")["available"])


def test_turning_one_omlx_server_off_leaves_the_other_on(isolated_db) -> None:
    from llm import network_discovery as discovery

    studio, laptop = _server("Studio", "192.168.1.20"), _server("Laptop", "192.168.1.21")
    models = {studio: "Studio-Model-oQ4", laptop: "Laptop-Model-oQ4"}
    for server_id, model in models.items():
        _discover(server_id, model)

    assert discovery.set_server_enabled(studio, False)

    assert [discovery.get_server(sid)["status"] for sid in (studio, laptop)] == ["disabled", "online"]
    assert [_available(sid, model) for sid, model in models.items()] == [False, True]

    assert discovery.set_server_enabled(studio, True)
    # Back on, it waits for its probe to decide online; the other server never moved.
    assert [discovery.get_server(sid)["status"] for sid in (studio, laptop)] == ["offline", "online"]


def test_switching_corsias_own_omlx_off_never_offers_setup_again(isolated_db, monkeypatch, tmp_path) -> None:
    import asyncio

    from api.network_servers import list_servers
    from llm import local_sources
    from llm import network_discovery as discovery
    from llm.managed_omlx_binary import MANAGED_INSTANCE_ID

    monkeypatch.setattr("infra.config.STATE_ROOT", tmp_path)
    # A Mac host: off Darwin the row reports never_local and no CORSIA oMLX by design.
    monkeypatch.setattr(local_sources, "host_never_runs_local", lambda: False)
    own = discovery.upsert_server(
        provider="omlx", instance_id=MANAGED_INSTANCE_ID, instance_name="CORSIA",
        host="127.0.0.1", port=8000, status="online", kind="managed", source="corsia",
    )
    laptop = _server("Laptop", "192.168.1.21")

    assert discovery.set_server_enabled(own, False)

    # Off is still CORSIA's own server: Settings and the picker offer no Set up, and its card
    # keeps the managed server's model actions.
    source = local_sources.omlx_source()
    assert (source["corsia_omlx"], source["corsia_omlx_online"]) == (True, False)
    rows = {row["id"]: row["corsia_omlx"] for row in asyncio.run(list_servers())["servers"]}
    assert rows == {own: True, laptop: False}
