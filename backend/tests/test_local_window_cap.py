"""The 262,144-token window earlier versions saved in CORSIA's own oMLX is taken back, and nothing else is."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest

from catalog_omlx_fixtures import _login_ok, _patch_httpx, _stub_network_helpers, fresh_db  # noqa: F401
from llm import local_downloads, local_model, local_sources
from llm.local_model import LocalModel

CAP = 262_144
NATIVE = 1_048_576
MODEL = LocalModel("org/Long-Model-oQ4e", 10, CAP)


class CappedOmlx:
    """oMLX's window rule (0.8.8 server.py): the saved per-model number wins, else the model's own window."""

    def __init__(self, native: int = NATIVE):
        self.saved: int | None = CAP
        self.native = native
        self.refuse = False
        self.writes: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/admin/api/login":
            return _login_ok()
        if path == f"/admin/api/models/{MODEL.model}/settings" and request.method == "PUT":
            body = json.loads(request.content)
            self.writes.append(body)
            if self.refuse:
                return httpx.Response(500, json={"detail": "no"})
            self.saved = body["max_context_window"]
            return httpx.Response(200, json={"success": True, "settings": {}})
        if path == "/v1/models/status":
            return httpx.Response(200, json={"models": [{
                "id": MODEL.model, "loaded": False, "engine_type": "llm",
                "max_context_window": self.saved or self.native, "model_context_length": self.native,
            }]})
        return httpx.Response(404, json={})


@pytest.fixture
def own_server(monkeypatch, tmp_path, fresh_db):  # noqa: F811
    # Only the two records move: the fixture's server key stays readable in its own state root.
    monkeypatch.setattr(local_model, "_record_path", lambda: tmp_path / "local-model.json")
    monkeypatch.setattr(local_downloads, "_path", lambda: tmp_path / "local-downloads.json")
    _stub_network_helpers(monkeypatch)
    monkeypatch.setattr(local_sources, "corsia_omlx_server", lambda *_a, **_k: {"id": "srv-test"})
    return fresh_db


def _discover() -> None:
    from llm.catalog import discover_network_models

    result = asyncio.run(discover_network_models("srv-test"))
    assert result["ok"], result


def _row_window(db_file) -> int:
    with sqlite3.connect(str(db_file)) as conn:
        return conn.execute("SELECT context_window FROM models WHERE provider = 'omlx'").fetchone()[0]


@pytest.mark.parametrize("installed_by", ["setup", "add_model"])
def test_an_earlier_install_gets_its_models_own_window_once(monkeypatch, own_server, installed_by):
    if installed_by == "setup":
        local_model.record_set_up(MODEL)
    else:
        local_downloads.write(local_downloads.Download(MODEL, speed=9.0, server_id="srv-test"))
    omlx = CappedOmlx()
    _patch_httpx(monkeypatch, omlx)

    _discover()

    assert omlx.writes == [{"max_context_window": None}]
    assert _row_window(own_server) == NATIVE
    recorded = (local_model.set_up_model() if installed_by == "setup"
                else local_downloads.get(MODEL.model).model)
    assert recorded.context_window == NATIVE

    # A person who then picks the same number in oMLX keeps it.
    omlx.saved = CAP
    _discover()
    assert len(omlx.writes) == 1 and _row_window(own_server) == CAP


def test_a_window_corsia_did_not_save_is_left_alone(monkeypatch, own_server):
    omlx = CappedOmlx()
    _patch_httpx(monkeypatch, omlx)

    _discover()  # no record: the person added this model in oMLX themselves
    local_model.record_set_up(LocalModel(MODEL.repository, 10, 131_072))
    _discover()  # CORSIA saved another number, so this one is the person's

    assert omlx.writes == [] and _row_window(own_server) == CAP


def test_a_model_that_holds_no_more_than_the_cap_is_left_alone(monkeypatch, own_server):
    local_model.record_set_up(MODEL)
    omlx = CappedOmlx(native=CAP)
    _patch_httpx(monkeypatch, omlx)

    _discover()

    assert omlx.writes == []


def test_another_omlx_server_is_left_alone(monkeypatch, own_server):
    local_model.record_set_up(MODEL)
    monkeypatch.setattr(local_sources, "corsia_omlx_server", lambda *_a, **_k: {"id": "srv-own"})
    omlx = CappedOmlx()
    _patch_httpx(monkeypatch, omlx)

    _discover()

    assert omlx.writes == []


def test_a_refused_change_keeps_the_model_and_is_tried_again(monkeypatch, own_server):
    local_model.record_set_up(MODEL)
    omlx = CappedOmlx()
    omlx.refuse = True
    _patch_httpx(monkeypatch, omlx)

    _discover()
    assert _row_window(own_server) == CAP and local_model.set_up_model().context_window == CAP

    omlx.refuse = False
    _discover()
    assert _row_window(own_server) == NATIVE
