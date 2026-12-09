"""The four oMLX job and cache proxy routes send the server's stored key, and nothing when none is stored.

Every value here is synthetic. The HTTP call is faked at the client boundary; the route code is real.
"""

from __future__ import annotations

import httpx
import pytest

from api import network_server_jobs as jobs

KEY = "disposable-server-key-0001"  # gitleaks:allow - a test fixture, not a credential


@pytest.fixture
def seen(isolated_db, monkeypatch):
    """Requests the routes send, with a throwaway server registered (no key yet)."""
    requests: list[httpx.Request] = []
    original = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"jobs": [], "caches": [], "ok": True}, request=request)

    class FakeClient(original):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(jobs.httpx, "AsyncClient", FakeClient)
    return requests


async def _server(with_key: bool) -> str:
    from infra.db_async import run_in_db
    from infra.key_store_servers import set_server_key
    from llm import network_discovery as nd

    server_id = await run_in_db(
        nd.upsert_server, "omlx", "mock.invalid", "Jobs", "mock.invalid", 5200, "online", kind="managed",
    )
    if with_key:
        await run_in_db(set_server_key, server_id, KEY)
    return server_id


_ROUTES = {
    "cache_status": lambda sid: jobs.cache_status(sid),
    "list_active_jobs": lambda sid: jobs.list_active_jobs(sid),
    "get_job": lambda sid: jobs.get_job(sid, "j1"),
    "cancel_job": lambda sid: jobs.cancel_job(sid, "j1"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("route", list(_ROUTES))
async def test_the_stored_key_reaches_the_request(seen, route, caplog):
    server_id = await _server(with_key=True)

    await _ROUTES[route](server_id)

    assert len(seen) == 1
    assert seen[0].headers.get("authorization") == f"Bearer {KEY}"
    assert KEY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("route", list(_ROUTES))
async def test_no_auth_is_sent_when_no_key_is_stored(seen, route):
    server_id = await _server(with_key=False)

    await _ROUTES[route](server_id)

    assert len(seen) == 1
    assert "authorization" not in seen[0].headers
