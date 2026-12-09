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
