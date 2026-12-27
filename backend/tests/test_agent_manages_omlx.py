"""An agent has CORSIA's oMLX download any model and change its server-wide settings, through the API.

The fake oMLX admin (``omlx_admin_fixtures``) stands in for the server; the routes, the
provider code and the admin sign-in are real.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth_fixtures import seed_account
from omlx_admin_fixtures import KEY, omlx  # noqa: F401
from service_log_fixtures import service_log  # noqa: F401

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
    monkeypatch.setattr(network_endpoints, "get_endpoints", lambda _sid: [{"host": "127.0.0.1"}])
    monkeypatch.setattr(network_endpoints, "_server_port", lambda sid: _SERVERS[sid]["port"])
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
    {"max_concurrent_requests": 3, "skip_api_key_verification": True},
    {"auth": {"skip_api_key_verification": False}},
    {"allow_unauthenticated_inference": True},
    {"tls_enabled": True},
    {"tls_port": 8443},
    {"tls_cert_file": "/tmp/cert.pem"},
    {"tls_key_file": "/tmp/server.pem"},
    {"max_concurrent_requests": 3, "TLS_a_later_oMLX_adds": True},
])
def test_settings_nobody_may_write_here_are_refused_before_oMLX(client, omlx, body):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json=body)

    assert response.status_code == 400
    assert omlx.requests == []


_PERSONS_SETTINGS = [
    {"splash_path": "/tmp/tool"},
    {"mcp_config": "/tmp/mcp.json"},
    {"model_dir": "/tmp/models"},
    {"model_dirs": ["/tmp/models"]},
    {"ssd_cache_dir": "/tmp/cache"},
    {"hf_endpoint": "https://models.example.com"},
    {"ms_endpoint": "https://models.example.com"},
    {"network_http_proxy": "http://127.0.0.1:9"},
    {"network_https_proxy": "http://127.0.0.1:9"},
    {"network_no_proxy": "*"},
    {"network_ca_bundle": "/tmp/ca.pem"},
    {"distributed_inference_enabled": True},
    {"claude_code_desktop_enabled": True},
    {"restart_desktop": True},
    {"a_setting_a_later_oMLX_adds": True},
]


@pytest.mark.parametrize("body", [
    *_PERSONS_SETTINGS,
    {"max_concurrent_requests": 3, "model_dir": "/tmp/models"},
    {"Model_Dir": "/tmp/models"},
])
def test_an_agent_is_told_a_setting_is_the_persons_before_oMLX(client, omlx, body):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json=body)

    assert response.status_code == 403
    assert next(name for name in body if name != "max_concurrent_requests") in response.json()["detail"]
    assert "signed-in person" in response.json()["detail"]
    assert "max_concurrent_requests" in response.json()["detail"]
    assert omlx.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "body", "told"), [
    (f"{BASE}/settings", {"model_fallback": True}, ("model_fallback", "signed-in person", "max_concurrent_requests")),
    (f"{BASE}/settings", {"caf\u00e9\r\nx-other: 1": True}, ("caf\u00e9\r\nx-other: 1", "signed-in person")),
    (f"{BASE}/models/m/settings", {"trust_remote_code": True},
     ("signed-in person", "run its own code", "server they run themselves", "oMLX's own settings")),
])
async def test_the_agents_api_tool_says_why_and_the_attempt_is_logged(client, omlx, service_log, path, body, told):  # noqa: F811
    """Agents reach these routes through ``corsia_api``, which drops an error's body."""
    from infra.corsia_agent import set_corsia_agent
    from infra.database import get_db
    from tests.registry_helpers import make_thread
    from tools.corsia_api import CorsiaApiTool

    db = get_db()
    agent = make_thread(db, prefix="conductor")
    assert set_corsia_agent(agent, db=db)

    answer = json.loads(await CorsiaApiTool().execute("PUT", path, body=body, _thread_id=agent))

    assert answer["status"] == 403
    assert all(words in answer["remedy"] for words in told), answer
    assert omlx.requests == []
    [line] = [line for line in service_log if "local model change refused" in line]
    assert agent in line and "ns-test" in line and "\n" not in line
    assert repr(next(iter(body))) in line


@pytest.mark.parametrize("body", _PERSONS_SETTINGS)
def test_the_signed_in_person_keeps_those_settings(client, omlx, body):  # noqa: F811
    person = "test-person-session"
    seed_account("u-person", person, kind="session")

    response = client.put(f"{BASE}/settings", params={"token": person}, json=body)

    assert response.status_code == 200
    assert omlx.writes("/global-settings") == [body]


@pytest.mark.parametrize("body", [
    {"cache_enabled": True, "ssd_cache_max_size": "500GB"},
    {"hot_cache_max_size": "48GB"},
    {"max_concurrent_requests": 6, "prefill_priority": "speed"},
    {"memory_guard_tier": "balanced", "idle_timeout_seconds": None},
    {"sampling_max_tokens": 65536},
])
def test_an_agent_can_tune_the_server(client, omlx, body):  # noqa: F811
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json=body)

    assert response.status_code == 200
    assert omlx.writes("/global-settings") == [body]


@pytest.mark.parametrize("server", [BASE, "/api/settings/network-servers/ns-own"])
@pytest.mark.parametrize("body", [
    {"trust_remote_code": True},
    {"trust_remote_code": "true"},
    {"Trust_Remote_Code": True},
    {"pinned": True, "extra": [{"trust_remote_code": True}]},
])
def test_a_models_own_code_is_not_turned_on_through_its_settings(client, omlx, server, body):  # noqa: F811
    response = client.put(f"{server}/models/m/settings?token={_TOKEN}", json=body)

    assert response.status_code == 403
    assert "signed-in person" in response.json()["detail"]
    assert omlx.requests == []


def test_the_signed_in_person_can_turn_on_a_models_own_code(client, omlx):  # noqa: F811
    seed_account("u-person", "test-person-session", kind="session")

    response = client.put(f"{BASE}/models/m/settings?token=test-person-session", json={"trust_remote_code": True})

    assert response.status_code == 200
    assert [body for method, _path, body in omlx.bodies if method == "PUT"] == [{"trust_remote_code": True}]


@pytest.mark.parametrize("value", [False, None])
def test_an_agent_can_turn_a_models_own_code_off(client, omlx, value):  # noqa: F811
    response = client.put(f"{BASE}/models/m/settings?token={_TOKEN}", json={"trust_remote_code": value})

    assert response.status_code == 200
    assert [body for method, _path, body in omlx.bodies if method == "PUT"] == [{"trust_remote_code": value}]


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
    response = client.put(f"{BASE}/settings?token={_TOKEN}", json={"sampling_max_tokens": 4096})

    assert response.status_code == 200
    assert omlx.writes("/global-settings") == [{"sampling_max_tokens": 4096}]


def test_a_cache_change_says_it_unloaded_the_models(client, omlx):  # noqa: F811
    saved = client.put(f"{BASE}/settings?token={_TOKEN}", json={"hot_cache_max_size": "48GB"})

    assert saved.status_code == 200
    assert saved.json() == {
        "runtime_applied": ["cache"],
        "note": "Cache settings were applied by unloading every loaded model; each reloads on its next request.",
    }


def test_a_change_oMLX_took_but_did_not_answer_is_not_called_unreachable(client, omlx):  # noqa: F811
    omlx.settings_unanswered = True

    response = client.put(f"{BASE}/settings?token={_TOKEN}", json={"hot_cache_max_size": "48GB"})

    assert response.status_code == 504
    assert response.json()["detail"] == (
        "oMLX took the change but did not answer in time; it may have applied. "
        "Read the settings back before sending it again."
    )
    read = client.get(f"{BASE}/settings?token={_TOKEN}")
    assert read.json()["settings"]["hot_cache_max_size"] == "48GB"

