"""Every route the app serves refuses a caller without sign-in, except the ones listed open.

Each route checks its caller itself, in several styles (a ``require_user`` dependency,
a ``token`` passed to ``authenticate`` in the handler, a first WebSocket frame), and
nothing else stops a new route from answering anyone. This walks every HTTP and
WebSocket route mounted on ``main.app`` and calls it with no credential:

- HTTP: once per method, path parameters filled with a placeholder, no body. Closed
  means 401 or 403. A 422 (validation ran before the check) is retried with required
  parameters and body filled with placeholders and an invalid credential in every
  accepted place at once (query, ``Authorization`` header, body); closed means that
  answers 401 or 403.
- WebSocket: the handshake frame carries no token. Closed means the socket is refused
  or closed with nothing sent but an error frame.

Anything else (200, a handler's 404, 405, 500, no answer within ``SECONDS``) answered
without sign-in. ``OPEN`` lists the routes that do so today, each with why; a route outside it
that answers fails this test, and so does an entry for a route that now refuses or no
longer exists, so the list only shrinks.

The caller is not a direct loopback peer, so routes that trust the local desktop shell
refuse it; their own tests cover that rule. Out of scope: routes only in
``e2e_app.py`` (not mounted in ``main``) and the separate Devices (LAN) listener.
Handlers that do run here cannot reach the network or start a process.
"""

from __future__ import annotations

import asyncio
import enum
import json
import os
import re
import socket
import subprocess
import sys
import types
import typing

import httpx
import pytest
from fastapi import params as fastapi_params
from fastapi.dependencies.utils import get_flat_dependant
from pydantic import BaseModel
from starlette.routing import WebSocketRoute

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PLACEHOLDER = "1"
INVALID = "not-a-real-credential"
# A refusal is decided before the handler does its work. Measured on a laptop over
# the 309 refusals among all 331 routes (329 HTTP, 2 WebSocket): median 0.7 ms,
# slowest 339 ms (sign-in, which hashes the password it is given), the other 308
# under 5 ms. Five seconds is about 15 times the slowest, room for a much slower CI
# runner, so running out of it means the handler went on to work for a caller
# without sign-in.
SECONDS = 5.0
CLIENT = ("testclient", 50000)
CLOSED = {401, 403}

_DEFAULT_DOCS = ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc")

OPEN: dict[tuple[str, str], str] = {
    ("GET", "/api/health"): "health check",
    ("GET", "/api/version"): "version",
    ("GET", "/api/auth/status"): "sign-in: whether any account exists yet",
    ("GET", "/api/upload/limits"): "upload size limits",
    ("GET", "/api/models"): "model catalog read (unscoped)",
    ("GET", "/api/models/{model_id:path}/profile"): "model catalog read",
    ("GET", "/api/devices/outside-address"): "device pairing: the address a person types",
    ("POST", "/api/devices/pair/start"): "device pairing",
    ("POST", "/api/devices/pair/finish"): "device pairing",
    ("POST", "/api/devices/identity"): "device pairing: host identity proof",
    ("POST", "/webhooks/{connector}"): "webhook: own signature check",
    ("POST", "/webhooks/{connector}/"): "webhook: own signature check",
    ("GET", "/{path:path}"): "the app's own pages and built files",
    ("POST", "/api/delegation/docs/feedback/{action}"): (
        "open today; owner to confirm: an unknown action answers 404 before the sign-in check"
    ),
    **{
        (method, path): "open today; owner to confirm: the framework's default API docs"
        for method in ("GET", "HEAD") for path in _DEFAULT_DOCS
    },
}


def _mounted_routes():
    """Yield ``(path, route)`` for every route on the app, through lazily included routers."""
    from main import app

    for entry in app.routes:
        contexts = getattr(entry, "effective_route_contexts", None)
        if contexts is None:
            yield entry.path, entry
            continue
        for context in contexts():
            yield context.path, context.original_route


def _http_routes():
    routes = [
        (method, path, route)
        for path, route in _mounted_routes()
        if not isinstance(route, WebSocketRoute)
        for method in route.methods
    ]
    return sorted(routes, key=lambda row: row[:2])


def _websocket_routes():
    routes = [(p, r) for p, r in _mounted_routes() if isinstance(r, WebSocketRoute)]
    return sorted(routes, key=lambda row: row[0])


def _filled(path: str) -> str:
    return re.sub(r"\{[^}]+\}", PLACEHOLDER, path)


class _Recorder:
    """The app, noting which endpoint served the last call, so a shadowed route shows."""

    def __init__(self, app):
        self.app = app
        self.endpoint = None

    async def __call__(self, scope, receive, send):
        self.endpoint = None
        try:
            await self.app(scope, receive, send)
        finally:
            self.endpoint = scope.get("endpoint")


async def _call(client, recorder, method, path, route, **credential):
    try:
        response = await asyncio.wait_for(
            client.request(method, _filled(path), **credential), SECONDS
        )
    except TimeoutError:
        return f"no answer in {SECONDS:.0f}s"
    if recorder.endpoint is not None and recorder.endpoint is not route.endpoint:
        return f"served by another route ({recorder.endpoint.__qualname__})"
    return response.status_code


def _sample(annotation):
    """A value that passes plain type validation for ``annotation``."""
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        return _sample(next(arg for arg in args if arg is not type(None)))
    if origin is typing.Annotated:
        return _sample(args[0])
    if origin is typing.Literal:
        return args[0]
    if origin in (list, set, tuple, frozenset) or annotation in (list, set, tuple):
        return []
    if origin is dict or annotation is dict:
        return {}
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        fields = annotation.model_fields.items()
        sample = {f.alias or n: _sample(f.annotation) for n, f in fields if f.is_required()}
        if annotation.model_config.get("extra") != "forbid" or "token" in sample:
            sample["token"] = INVALID
        return sample
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return next(iter(annotation)).value
    if annotation is bool:
        return False
    if annotation in (int, float):
        return 1
    return PLACEHOLDER


def _invalid_credential_call(route) -> dict:
    """Request arguments that pass validation and carry an invalid credential everywhere."""
    flat = get_flat_dependant(route.dependant)
    params = {
        q.alias: _sample(q.field_info.annotation)
        for q in flat.query_params if q.field_info.is_required()
    }
    call: dict[str, typing.Any] = {
        "params": {**params, "token": INVALID},
        "headers": {"Authorization": f"Bearer {INVALID}"},
    }
    body = getattr(route, "body_field", None)
    if body is None:
        return call
    model = body.field_info.annotation
    sample = _sample(model)
    if not isinstance(body.field_info, fastapi_params.Form):
        return {**call, "json": sample}
    # A form body is always a generated model; its file fields go as files.
    upload = {n for n, f in model.model_fields.items() if "UploadFile" in str(f.annotation)}
    call["files"] = {name: ("placeholder.txt", b"x", "text/plain") for name in upload}
    call["data"] = {k: v for k, v in sample.items() if k not in upload}
    return call


async def _http_answer(client, recorder, method, path, route):
    """The status a caller without sign-in gets, or what happened instead."""
    answer = await _call(client, recorder, method, path, route)
    if answer != 422:
        return answer
    return await _call(client, recorder, method, path, route, **_invalid_credential_call(route))


def _is_error_frame(message) -> bool:
    try:
        return json.loads(message.get("text") or "").get("type") == "error"
    except (ValueError, AttributeError):
        return False


async def _websocket_answer(app, path):
    """Open the socket, send a handshake frame with no token, and report what came back."""
    scope = {
        "type": "websocket", "path": _filled(path), "raw_path": _filled(path).encode(),
        "root_path": "", "scheme": "ws", "query_string": b"", "headers": [],
        "client": CLIENT, "server": ("testserver", 80), "subprotocols": [],
        "asgi": {"version": "3.0"}, "state": {},
    }
    inbound = [
        {"type": "websocket.connect"},
        {"type": "websocket.receive", "text": json.dumps({})},
    ]
    sent = []

    async def receive():
        if inbound:
            return inbound.pop(0)
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    try:
        await asyncio.wait_for(app(scope, receive, send), SECONDS)
    except TimeoutError:
        return f"still open after {SECONDS:.0f}s, sent {sent}"
    frames = [m for m in sent if m["type"] == "websocket.send"]
    unexpected = [frame for frame in frames if not _is_error_frame(frame)]
    ended = any(m["type"] in ("websocket.close", "websocket.http.response.start") for m in sent)
    if unexpected or not ended:
        return f"answered: {sent}"
    return "closed"


@pytest.fixture
def sealed(monkeypatch):
    """No network and no processes for a handler that does run."""

    def refuse(*_args, **_kwargs):
        raise OSError("this test does not reach the network or start a process")

    async def refuse_async(*_args, **_kwargs):
        refuse()

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(subprocess.Popen, "__init__", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_async)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse_async)


async def test_every_http_route_refuses_a_caller_without_sign_in(isolated_db, sealed):
    from main import app

    recorder = _Recorder(app)
    transport = httpx.ASGITransport(app=recorder, raise_app_exceptions=False, client=CLIENT)
    answered, now_closed = [], []
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for method, path, route in _http_routes():
            answer = await _http_answer(client, recorder, method, path, route)
            listed = (method, path) in OPEN
            if answer not in CLOSED and not listed:
                answered.append(f"{method} {path} -> {answer}")
            elif answer in CLOSED and listed:
                now_closed.append(f"{method} {path} -> {answer}")
    assert not answered, (
        "These routes answer a caller without sign-in. Check the caller, or list the route "
        "in OPEN with why it must be open:\n" + "\n".join(answered)
    )
    assert not now_closed, (
        "These OPEN routes now refuse a caller without sign-in; remove them from OPEN so "
        "this test keeps them closed:\n" + "\n".join(now_closed)
    )


async def test_every_websocket_route_refuses_a_caller_without_sign_in(isolated_db, sealed):
    from main import app

    answered, now_closed = [], []
    for path, _route in _websocket_routes():
        answer = await _websocket_answer(app, path)
        listed = ("WS", path) in OPEN
        if answer != "closed" and not listed:
            answered.append(f"WS {path} -> {answer}")
        elif answer == "closed" and listed:
            now_closed.append(f"WS {path}")
    assert not answered, (
        "These sockets answer a caller without sign-in. Check the caller, or list the route "
        "in OPEN with why it must be open:\n" + "\n".join(answered)
    )
    assert not now_closed, (
        "These OPEN sockets now refuse a caller without sign-in; remove them from OPEN so "
        "this test keeps them closed:\n" + "\n".join(now_closed)
    )


def test_every_open_entry_names_a_route_that_exists():
    mounted = {(method, path) for method, path, _ in _http_routes()}
    mounted |= {("WS", path) for path, _ in _websocket_routes()}
    stale = sorted(set(OPEN) - mounted)
    assert not stale, f"OPEN lists routes the app no longer serves; remove them: {stale}"
