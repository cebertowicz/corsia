"""The routes the command line and the lifecycle script call take their credential from the header or the address.

Each handler signs its caller in itself, so the sign-in it calls is replaced by one that
notes the credential it was given and refuses. Nothing past the sign-in runs: several of
these routes restart the service.
"""

from __future__ import annotations

import os
import sys

import anyio
import httpx
import pytest
from auth_fixtures import seed_account
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_IN_HEADER = "from-the-header"
_IN_ADDRESS = "from-the-address"
_HEADERS = {"Authorization": f"Bearer {_IN_HEADER}"}
_THREAD = "/api/delegation/threads/no-such-thread"

_ROUTES = [
    ("POST", "/api/delegation/threads", {}, {}),
    ("POST", f"{_THREAD}/send", {}, {}),
    ("GET", f"{_THREAD}/status", {}, None),
    ("POST", f"{_THREAD}/set-model", {}, {}),
    ("POST", "/api/delegation/docs/comments", {}, {}),
    ("POST", "/api/delegation/docs/feedback/submit", {}, {"artifact_id": "a", "as_session_id": "s"}),
    ("PATCH", "/api/delegation/docs/comments/no-such-comment", {}, {}),
    ("GET", "/api/artifacts/no-such-artifact/comments", {}, None),
    ("GET", "/api/artifacts/resolve", {}, None),
    ("POST", "/api/system/drain", {}, {}),
    ("GET", "/api/system/drain", {}, None),
    ("DELETE", "/api/system/drain", {"operation_id": "o"}, None),
    ("POST", "/api/system/drain/update", {}, {}),
    ("POST", "/api/system/drain/ready", {}, {}),
    ("POST", "/api/system/drain/hard-cap", {}, {}),
]
_every_route = pytest.mark.parametrize(
    ("method", "path", "params", "body"), _ROUTES, ids=[f"{row[0]} {row[1]}" for row in _ROUTES],
)


def _routers():
    from api import delegation, delegation_docs, delegation_model, doc_comments, drain, registry

    return delegation, delegation_docs, delegation_model, doc_comments, drain, registry


@pytest.fixture
def app():
    app = FastAPI()
    for module in _routers():
        app.include_router(module.router)
    return app


@pytest.fixture
def given(monkeypatch):
    """The credentials the handlers asked the sign-in about, in order. Every one is refused."""
    asked = []

    def refuse(credential):
        asked.append(credential)

    async def refuse_async(credential):
        asked.append(credential)

    for module in _routers():
        for name, stand_in in (("authenticate", refuse), ("authenticate_async", refuse_async)):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, stand_in)
    return asked


@_every_route
def test_the_header_is_read(app, given, method, path, params, body):
    response = TestClient(app).request(method, path, params=params, json=body, headers=_HEADERS)
    assert (response.status_code, given) == (401, [_IN_HEADER]), response.text


@_every_route
def test_the_address_is_still_read_and_wins(app, given, method, path, params, body):
    client = TestClient(app)
    for headers in ({}, _HEADERS):
        response = client.request(
            method, path, params={**params, "token": _IN_ADDRESS}, json=body, headers=headers,
        )
        assert response.status_code == 401, response.text
    assert given == [_IN_ADDRESS, _IN_ADDRESS]


@_every_route
def test_no_credential_is_refused_by_the_sign_in(app, given, method, path, params, body):
    response = TestClient(app).request(method, path, params=params, json=body)
    assert (response.status_code, given) == (401, [""]), response.text


@_every_route
def test_the_credential_is_read_with_every_worker_thread_busy(app, given, method, path, params, body):
    """A restart's own calls must not wait behind page reads, which hold these threads."""

    async def call():
        threads = anyio.to_thread.current_default_thread_limiter()
        held = [object() for _ in range(int(threads.total_tokens))]
        for holder in held:
            threads.acquire_on_behalf_of_nowait(holder)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with anyio.fail_after(5):
                    return await client.request(method, path, params=params, json=body, headers=_HEADERS)
        finally:
            for holder in held:
                threads.release_on_behalf_of(holder)

    response = anyio.run(call)
    assert (response.status_code, given) == (401, [_IN_HEADER]), response.text


def test_a_real_credential_in_the_header_signs_in(app):
    seed_account("u-command-header", _IN_HEADER)
    client = TestClient(app)
    assert client.get(f"{_THREAD}/status", headers=_HEADERS).status_code == 404
    assert client.get(f"{_THREAD}/status").status_code == 401
    assert client.get(f"{_THREAD}/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
