"""A model's name reaches oMLX as one name, whatever characters it holds.

The stand-in has oMLX's own route shapes (``omlx/server.py``, ``omlx/admin/routes.py``)
and real routing, so a name that changed the address would land on another route.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import FastAPI, Request, Response

from llm.catalog_network_models import _enrich_generation_configs
from llm.providers import omlx
from llm.providers import omlx_endpoints as ep
from omlx_admin_fixtures import CFG

NAMES = [
    "qwen3.6-35b-4bit",
    "Org/Model",
    "model/profiles",
    "..",
    ".",
    "../../another/route?x=",
    "a b#c?d%2Fe",
]


@pytest.fixture
def reached(monkeypatch):
    """The routes the stand-in answered on, in order, sign-in left out."""
    seen: list[str] = []
    app = FastAPI()

    @app.post("/admin/api/login")
    def login(response: Response):
        response.set_cookie("omlx_admin_session", "made-up")
        return {}

    def note(request: Request):
        seen.append(request.scope["route"].path)
        return {}

    for method, path in (
        ("POST", "/v1/models/{model_id}/load"),
        ("POST", "/v1/models/{model_id}/unload"),
        ("PUT", "/admin/api/models/{model_id}/settings"),
        ("PUT", "/admin/api/models/{model_id}/profiles/{name}"),
        ("GET", "/admin/api/models/{model_id}/generation_config"),
        ("GET", "/{rest:path}"),
        ("PUT", "/{rest:path}"),
        ("POST", "/{rest:path}"),
    ):
        app.add_api_route(path, note, methods=[method])

    real_init = httpx.AsyncClient.__init__

    def patched(self, *args, **kwargs):
        real_init(self, *args, **{**kwargs, "transport": httpx.ASGITransport(app=app)})

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched)
    ep._sessions.clear()
    ep._login_locks.clear()
    yield seen
    ep._sessions.clear()
    ep._login_locks.clear()


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(("call", "route"), [
    (lambda name: omlx.load_model(CFG, name), "/v1/models/{model_id}/load"),
    (lambda name: omlx.unload_model(CFG, name), "/v1/models/{model_id}/unload"),
    (lambda name: omlx.update_model_settings(CFG, name, {"pinned": True}), "/admin/api/models/{model_id}/settings"),
    (lambda name: omlx.get_model_config(CFG, name), "/admin/api/models/{model_id}/generation_config"),
    (lambda name: _enrich_generation_configs(CFG, {name: {}}), "/admin/api/models/{model_id}/generation_config"),
], ids=["load", "unload", "settings", "config", "catalog"])
def test_a_model_name_never_changes_the_route(reached, call, route, name):
    asyncio.run(call(name))
    assert reached[0] == route
    assert set(reached) <= {route, "/{rest:path}"}


def test_an_ordinary_name_is_sent_as_it_is():
    assert ep.path_name("Qwen3.6-35B_4bit") == "Qwen3.6-35B_4bit"
