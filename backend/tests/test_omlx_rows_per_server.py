"""Two oMLX servers serving one model id each keep their own catalog row."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from catalog_omlx_fixtures import _Router, _patch_httpx, _resp, fresh_db  # noqa: F401

SHARED = "Shared-Model-oQ4"
SERVERS = {"srv-a": (5100, "Only-A-4bit"), "srv-b": (5200, "Only-B-4bit")}


def _stub_two_servers(monkeypatch):
    from llm import network_discovery as nd
    from llm import network_endpoints as ne
    from llm import reasoning_config as rc

    def server(sid):
        if sid not in SERVERS:
            return None
        return {
            "id": sid, "provider": "omlx", "instance_id": f"inst-{sid}",
            "instance_name": f"Mac {sid}", "host": "127.0.0.1",
            "port": SERVERS[sid][0], "status": "online",
        }

    monkeypatch.setattr(nd, "get_server", server)
    monkeypatch.setattr(ne, "build_api_base", lambda sid: f"http://127.0.0.1:{SERVERS[sid][0]}/v1")
    monkeypatch.setattr(ne, "build_mgmt_base", lambda sid: f"http://127.0.0.1:{SERVERS[sid][0]}/admin/api")
    monkeypatch.setattr(rc, "reasoning_config_for", lambda *a, **kw: None)


def _sweep(monkeypatch, server_id: str) -> dict:
    from llm.catalog_network_models import discover_network_models

    own = SERVERS[server_id][1]
    _patch_httpx(monkeypatch, _Router({
        ("GET", "/v1/models/status"): _resp(200, {"models": [
            {"id": SHARED, "loaded": True, "engine_type": "llm"},
            {"id": own, "loaded": False, "engine_type": "llm"},
        ]}),
        ("GET", "/admin/api/status"): _resp(200, {"device": "mlx"}),
    }))
    result = asyncio.run(discover_network_models(server_id))
    assert result["ok"], result
    return result


def _rows(db_file) -> dict[str, dict]:
    with sqlite3.connect(str(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, provider_model_id, litellm_model, available, metadata_json "
            "FROM models WHERE provider = 'omlx'"
        ).fetchall()
    return {row["litellm_model"]: dict(row) for row in rows}


def _seed_row(db_file, row_id: str, pmid: str, litellm_model: str) -> None:
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """INSERT INTO models (id, provider, provider_model_id, litellm_model,
               display_name, backend, source, created_at, updated_at)
               VALUES (?, 'omlx', ?, ?, ?, 'network', 'discovered', 't0', 't0')""",
            (row_id, pmid, litellm_model, pmid),
        )


def test_shared_model_keeps_one_row_per_server_across_alternating_sweeps(monkeypatch, fresh_db):
    _stub_two_servers(monkeypatch)
    first: dict[str, str] = {}
    swept: set[str] = set()
    for server_id in ("srv-a", "srv-b", "srv-a", "srv-b", "srv-b", "srv-a", "srv-b"):
        _sweep(monkeypatch, server_id)
        swept.add(server_id)
        rows = _rows(fresh_db)
        for sid in swept:
            row = rows[f"omlx@{sid}/{SHARED}"]
            assert row["provider_model_id"] == f"{sid}/{SHARED}"
            # The row a sweep first wrote is the row every later sweep keeps.
            assert first.setdefault(sid, row["id"]) == row["id"]

    rows = _rows(fresh_db)
    assert set(rows) == {
        f"omlx@srv-a/{SHARED}", f"omlx@srv-b/{SHARED}",
        "omlx@srv-a/Only-A-4bit", "omlx@srv-b/Only-B-4bit",
    }
    assert all(row["available"] == 1 for row in rows.values())
    assert first["srv-a"] != first["srv-b"]


def test_catalog_lists_the_shared_model_under_each_server(monkeypatch, fresh_db):
    import json

    from llm import catalog

    _stub_two_servers(monkeypatch)
    _sweep(monkeypatch, "srv-a")
    _sweep(monkeypatch, "srv-b")

    listed = [
        row for row in catalog.list_models(provider="omlx", include_unavailable=False)
        if row["display_name"] == SHARED
    ]
    assert sorted(json.loads(row["metadata_json"])["server_id"] for row in listed) == ["srv-a", "srv-b"]


def test_pinned_row_dispatches_to_its_own_server_with_the_bare_model_id(monkeypatch, fresh_db):
    from llm.local_backends import OmlxBackend
    from llm.resolution import resolve_execution_target

    _stub_two_servers(monkeypatch)
    _sweep(monkeypatch, "srv-a")
    pinned = _rows(fresh_db)[f"omlx@srv-a/{SHARED}"]["id"]

    for server_id in ("srv-b", "srv-a", "srv-b", "srv-b"):
        _sweep(monkeypatch, server_id)
        with sqlite3.connect(str(fresh_db)) as db:
            db.row_factory = sqlite3.Row
            target = resolve_execution_target(pinned, db=db)
        assert target.transport_model == f"omlx@srv-a/{SHARED}"
        params = OmlxBackend().make_provider_params(target.transport_model)
        assert params["model"] == f"openai/{SHARED}"
        assert params["omlx_server_id"] == "srv-a"
        assert params["api_base"] == "http://127.0.0.1:5100/v1"


def test_pre_fix_shared_row_stays_with_the_server_it_names(monkeypatch, fresh_db):
    """An install upgraded with one bare-id row keeps it on its server; the other gets a new row."""
    _stub_two_servers(monkeypatch)
    _seed_row(fresh_db, "vmlx-old", SHARED, f"omlx@srv-b/{SHARED}")

    for server_id in ("srv-a", "srv-b", "srv-a"):
        _sweep(monkeypatch, server_id)

    rows = _rows(fresh_db)
    old = rows[f"omlx@srv-b/{SHARED}"]
    assert old["id"] == "vmlx-old"
    assert old["provider_model_id"] == f"srv-b/{SHARED}"
    assert rows[f"omlx@srv-a/{SHARED}"]["id"] != "vmlx-old"


def test_stale_sweep_reaps_only_its_own_server_rows(monkeypatch, fresh_db):
    _stub_two_servers(monkeypatch)
    _sweep(monkeypatch, "srv-a")
    _sweep(monkeypatch, "srv-b")
    _seed_row(fresh_db, "vmlx-gone", "srv-a/Gone-4bit", "omlx@srv-a/Gone-4bit")

    assert _sweep(monkeypatch, "srv-a")["missing"] == 1

    rows = _rows(fresh_db)
    assert "omlx@srv-a/Gone-4bit" not in rows
    assert {f"omlx@srv-a/{SHARED}", f"omlx@srv-b/{SHARED}"} <= set(rows)


def test_name_fallback_refuses_when_several_servers_serve_the_model(monkeypatch, fresh_db):
    from llm import catalog, context_window
    from llm.resolution import catalog_row

    _stub_two_servers(monkeypatch)
    _sweep(monkeypatch, "srv-a")
    _sweep(monkeypatch, "srv-b")
    stale = f"omlx@srv-renamed/{SHARED}"

    assert catalog.get_model_by_litellm(stale) is None
    assert context_window._catalog_row(stale) is None
    with sqlite3.connect(str(fresh_db)) as db:
        db.row_factory = sqlite3.Row
        with pytest.raises(ValueError, match="ambiguous model transport identity"):
            catalog_row(stale, db=db)
        # A model one server serves still resolves through the fallback.
        assert catalog_row("omlx@srv-renamed/Only-A-4bit", db=db)["litellm_model"] == "omlx@srv-a/Only-A-4bit"
    assert catalog.get_model_by_litellm("omlx@srv-renamed/Only-B-4bit")["litellm_model"] == "omlx@srv-b/Only-B-4bit"
    assert context_window._catalog_row("omlx@srv-renamed/Only-B-4bit")["litellm_model"] == "omlx@srv-b/Only-B-4bit"


def test_server_model_list_links_each_server_to_its_own_row(monkeypatch, fresh_db):
    from llm.network_catalog_ids import add_catalog_ids

    _stub_two_servers(monkeypatch)
    _sweep(monkeypatch, "srv-a")
    _sweep(monkeypatch, "srv-b")
    rows = _rows(fresh_db)

    for sid in SERVERS:
        listed = [{"model_id": SHARED, "context_length": None}]
        add_catalog_ids(listed, "omlx", sid)
        assert listed[0]["db_id"] == rows[f"omlx@{sid}/{SHARED}"]["id"]
