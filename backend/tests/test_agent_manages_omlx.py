"""An agent has CORSIA's oMLX download any model and change its server-wide settings, through the API.

The fake oMLX admin (``omlx_admin_fixtures``) stands in for the server; the routes, the
provider code and the admin sign-in are real.
"""

from __future__ import annotations

import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth_fixtures import seed_account
from omlx_admin_fixtures import KEY, omlx  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TOKEN = "test-token-02"
BASE = "/api/settings/network-servers/ns-test"
OFF_LIST_REPO = "mlx-community/SmolLM2-135M-Instruct-8bit"


_SERVERS = {
    "ns-test": {"id": "ns-test", "provider": "omlx", "host": "127.0.0.1", "port": 5100,
                "kind": "managed", "source": "corsia", "instance_id": "corsia-managed"},
    "ns-own": {"id": "ns-own", "provider": "omlx", "host": "192.168.1.20", "port": 8000},
}


@pytest.fixture
def client(monkeypatch, omlx):  # noqa: F811
    seed_account("u-test", _TOKEN)
    from infra import key_store_servers
    from llm import network_discovery, network_endpoints

    monkeypatch.setattr(
        network_discovery, "get_server",
        lambda sid: _SERVERS.get(sid),
    )
    monkeypatch.setattr(network_endpoints, "get_active_endpoint", lambda _sid: {"host": "127.0.0.1"})
    monkeypatch.setattr(key_store_servers, "resolve_server", lambda _sid: KEY)

    from api.network_servers import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _post(client, path, body):
    return client.post(f"{BASE}{path}?token={_TOKEN}", json=body)


def test_a_model_off_the_recommended_list_is_downloaded_and_followed(client, omlx):  # noqa: F811
    started = _post(client, "/models/download", {"repo_id": OFF_LIST_REPO})

    assert started.status_code == 200
    assert started.json() == {"success": True, "task": {"task_id": "task-1"}}
    [sent] = [body for method, path, body in omlx.bodies if (method, path) == ("POST", "/admin/api/hf/download")]
    assert sent["repo_id"] == OFF_LIST_REPO

    task = client.get(f"{BASE}/models/download/task-1?token={_TOKEN}")
    assert task.status_code == 200
    assert task.json()["task"]["status"] == "completed"
    assert client.get(f"{BASE}/models/download/nope?token={_TOKEN}").status_code == 404


def test_a_server_without_its_admin_key_says_so(client, omlx, monkeypatch):  # noqa: F811
    from infra import key_store_servers

    monkeypatch.setattr(key_store_servers, "resolve_server", lambda _sid: None)

    for response in (_post(client, "/models/download", {"repo_id": OFF_LIST_REPO}),
                     client.put(f"{BASE}/settings?token={_TOKEN}", json={"max_concurrent_requests": 3})):
        assert response.status_code == 503
        assert response.json()["detail"] == "oMLX needs its admin key"
    assert omlx.requests == []


def test_a_server_wide_setting_is_saved_and_reads_back(client, omlx):  # noqa: F811
    saved = client.put(f"{BASE}/settings?token={_TOKEN}", json={"max_concurrent_requests": 3})

    assert saved.status_code == 200
    assert saved.json() == {"runtime_applied": ["max_concurrent_requests"]}
    assert omlx.writes("/global-settings") == [{"max_concurrent_requests": 3}]
    read = client.get(f"{BASE}/settings?token={_TOKEN}")
    assert read.json()["settings"]["max_concurrent_requests"] == 3


@pytest.mark.parametrize("body", [
    {"admin_api_key": "x"},
    {"scheduler": {"access_token": "x"}},
    {"sub_keys": [{"name": "a", "key": "x"}]},
    {"max_concurrent_requests": 3, "host": "0.0.0.0"},
    {"port": 9000},
    {"server": {"port": 9000}},
])
def test_credentials_and_the_listener_are_refused_before_oMLX(client, omlx, body):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json=body)

    assert response.status_code == 400
    assert omlx.requests == []


def test_a_persons_own_oMLX_is_never_written_to(client, omlx):  # noqa: F811
    own = "/api/settings/network-servers/ns-own"
    responses = [
        client.post(f"{own}/models/download?token={_TOKEN}", json={"repo_id": OFF_LIST_REPO}),
        client.get(f"{own}/models/download/task-1?token={_TOKEN}"),
        client.put(f"{own}/settings?token={_TOKEN}", json={"max_concurrent_requests": 3}),
    ]

    assert [r.status_code for r in responses] == [403, 403, 403]
    assert omlx.requests == []


def test_a_download_oMLX_does_not_accept_is_not_reported_as_started(client, monkeypatch):  # noqa: F811
    from llm.providers import omlx_downloads

    class _Refused:
        status_code = 200
        text = ""

        def json(self):
            return {"success": False}

    async def refused(*_a, **_k):
        return _Refused()

    monkeypatch.setattr(omlx_downloads, "admin_request", refused)
    response = _post(client, "/models/download", {"repo_id": OFF_LIST_REPO})

    assert response.status_code == 502


def test_token_counts_are_not_mistaken_for_credentials(client, omlx):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json={"max_tokens": 4096})

    assert response.status_code == 200
    assert omlx.writes("/global-settings") == [{"max_tokens": 4096}]


def test_a_cache_change_says_it_unloaded_the_models(client, omlx):  # noqa: F811
    saved = client.put(f"{BASE}/settings?token={_TOKEN}", json={"ssd_cache_dir": "/Volumes/cache"})

    assert saved.status_code == 200
    assert saved.json() == {
        "runtime_applied": ["cache"],
        "note": "Cache settings were applied by unloading every loaded model; each reloads on its next request.",
    }


def test_a_change_oMLX_took_but_did_not_answer_is_not_called_unreachable(client, omlx):  # noqa: F811
    omlx.settings_unanswered = True

    response = client.put(f"{BASE}/settings?token={_TOKEN}", json={"ssd_cache_dir": "/Volumes/cache"})

    assert response.status_code == 504
    assert response.json()["detail"] == (
        "oMLX took the change but did not answer in time; it may have applied. "
        "Read the settings back before sending it again."
    )
    read = client.get(f"{BASE}/settings?token={_TOKEN}")
    assert read.json()["settings"]["ssd_cache_dir"] == "/Volumes/cache"


def test_a_settings_write_waits_out_a_model_unload(monkeypatch):
    """The 10 s read bound cut off oMLX's in-request unload (#4031); the write waits past corsia_api's cap."""
    import asyncio

    from llm.providers import omlx_settings
    from tools.corsia_api import REQUEST_TIMEOUT_SECONDS

    seen = {}

    class _Saved:
        status_code = 200

        def json(self):
            return {"runtime_applied": []}

    async def admin_request(_cfg, _method, _path, *, json=None, timeout=None):
        seen["timeout"] = timeout
        return _Saved()

    monkeypatch.setattr(omlx_settings, "admin_request", admin_request)
    asyncio.run(omlx_settings.save_global_settings({"server_id": "ns-test"}, {"ssd_cache_dir": "/x"}))

    assert seen["timeout"].read > REQUEST_TIMEOUT_SECONDS
    assert seen["timeout"].connect <= 10
