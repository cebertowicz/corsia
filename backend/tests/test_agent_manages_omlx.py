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


@pytest.fixture
def client(monkeypatch, omlx):  # noqa: F811
    seed_account("u-test", _TOKEN)
    from infra import key_store_servers
    from llm import network_discovery, network_endpoints

    monkeypatch.setattr(
        network_discovery, "get_server",
        lambda sid: {"id": sid, "provider": "omlx", "host": "127.0.0.1", "port": 5100} if sid == "ns-test" else None,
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


def test_token_counts_are_not_mistaken_for_credentials(client, omlx):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json={"max_tokens": 4096})

    assert response.status_code == 200
    assert omlx.writes("/global-settings") == [{"max_tokens": 4096}]
