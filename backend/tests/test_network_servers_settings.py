
from __future__ import annotations

import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

from auth_fixtures import seed_account
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TOKEN = "test-token-01"


@pytest.fixture
def client(tmp_path, monkeypatch):
    seed_account("u-test", _TOKEN)

    from llm import network_discovery as _nd
    monkeypatch.setattr(
        _nd,
        "get_server",
        lambda sid: {"id": sid, "provider": "omlx", "host": "127.0.0.1", "port": 5100}
        if sid == "ns-test"
        else None,
    )

    from api.network_servers import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)



@pytest.mark.parametrize(
    "method,path",
    [
        ("get", ""),
        ("post", ""),
        ("get", "/ns-test"),
        ("delete", "/ns-test"),
        ("get", "/ns-test/models"),
        ("post", "/ns-test/models/load"),
        ("post", "/ns-test/models/unload"),
        ("get", "/ns-test/settings"),
        ("post", "/ns-test/lifecycle/stop"),
        ("get", "/ns-test/models/m/runtime-info"),
        ("get", "/ns-test/models/m/settings"),
        ("put", "/ns-test/models/m/settings"),
        ("put", "/ns-test/settings"),
        ("post", "/ns-test/models/download"),
        ("get", "/ns-test/models/download/t1"),
        ("get", "/ns-test/cache/status"),
        ("get", "/ns-test/jobs/active"),
        ("get", "/ns-test/jobs/j1"),
        ("delete", "/ns-test/jobs/j1"),
    ],
)
@pytest.mark.parametrize("query", ["", "?token=not-a-real-credential"])
def test_every_route_refuses_a_missing_or_unknown_credential(client, method, path, query):
    # The backend listens on 0.0.0.0, so these routes must not act for an
    # anonymous caller on the local network.
    with patch("llm.providers.omlx.get_settings", new=AsyncMock()) as provider:
        r = client.request(method, f"/api/settings/network-servers{path}{query}")
    assert r.status_code == 401
    provider.assert_not_awaited()


def test_get_settings_unknown_server_404s(client):
    r = client.get(f"/api/settings/network-servers/ns-missing/settings?token={_TOKEN}")
    assert r.status_code == 404
    assert "Server not found" in r.json()["detail"]


def test_get_settings_returns_daemon_payload(client):
    payload = {
        "ok": True,
        "server": {"host": "127.0.0.1", "port": 5100, "log_level": "INFO"},
        "sampling_defaults": {"temperature": 0.7},
        "sampling_clamps": {"temperature": [0.0, 5.0]},
        "metadata": {"boot_only": ["host", "port"], "hot_applicable": ["log_level"], "computed": []},
    }
    with patch("llm.providers.omlx.get_settings", new=AsyncMock(return_value=payload)):
        r = client.get(f"/api/settings/network-servers/ns-test/settings?token={_TOKEN}")
    assert r.status_code == 200
    body = r.json()
    assert "ok" not in body
    assert body["server"]["log_level"] == "INFO"
    assert body["metadata"]["boot_only"] == ["host", "port"]


def test_get_settings_503_when_daemon_unreachable(client):
    with patch(
        "llm.providers.omlx.get_settings",
        new=AsyncMock(return_value={"ok": False, "message": "Connection refused"}),
    ):
        r = client.get(f"/api/settings/network-servers/ns-test/settings?token={_TOKEN}")
    assert r.status_code == 503
    assert "Connection refused" in r.json()["detail"]



def test_lifecycle_invalid_action_400s(client):
    r = client.post(
        f"/api/settings/network-servers/ns-test/lifecycle/restart?token={_TOKEN}"
    )
    assert r.status_code == 400
    assert "Invalid lifecycle action" in r.json()["detail"]


def test_lifecycle_unknown_server_404s(client):
    r = client.post(
        f"/api/settings/network-servers/ns-missing/lifecycle/start?token={_TOKEN}"
    )
    assert r.status_code == 404


def test_lifecycle_reload_dispatches_to_discover(client):
    discover_payload = {
        "ok": True, "discovered": 4, "updated": 2, "missing": 0,
    }
    with patch(
        "llm.catalog.discover_network_models",
        new=AsyncMock(return_value=discover_payload),
    ):
        r = client.post(
            f"/api/settings/network-servers/ns-test/lifecycle/reload?token={_TOKEN}"
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["discovered"] == 4
    assert "4" in body["message"]


def test_lifecycle_reload_logs_failure_and_shows_retry(client, caplog):
    with patch(
        "llm.catalog.discover_network_models",
        new=AsyncMock(return_value={
            "ok": False, "discovered": 0, "updated": 0, "missing": 0,
            "error": "Server is offline",
        }),
    ):
        r = client.post(
            f"/api/settings/network-servers/ns-test/lifecycle/reload?token={_TOKEN}"
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["message"] == "Couldn’t refresh the model list. Try again."
    assert body["ref"].startswith("local-")
    assert f"reference={body['ref']}: Server is offline" in caplog.text


def test_lifecycle_start_dispatches_to_provider_connector(client, monkeypatch):
    from llm import network_discovery as _nd
    monkeypatch.setattr(_nd, "update_server_status", lambda *a, **k: None)
    with patch(
        "llm.providers.omlx.start_server",
        new=AsyncMock(return_value={
            "ok": True,
            "pid": 12345,
            "host": "127.0.0.1",
            "port": 5200,
            "message": "oMLX started on 127.0.0.1:5200 (pid 12345)",
        }),
    ):
        r = client.post(
            f"/api/settings/network-servers/ns-test/lifecycle/start?token={_TOKEN}"
        )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["pid"] == 12345


def test_lifecycle_stop_dispatches_to_provider_connector(client, monkeypatch):
    from llm import network_discovery as _nd
    monkeypatch.setattr(_nd, "update_server_status", lambda *a, **k: None)
    with patch(
        "llm.providers.omlx.stop_server",
        new=AsyncMock(return_value={"ok": True, "message": "Stopped"}),
    ):
        r = client.post(
            f"/api/settings/network-servers/ns-test/lifecycle/stop?token={_TOKEN}"
        )
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_a_failed_stop_carries_a_reference_logged_with_it(client, caplog):
    with patch(
        "llm.providers.omlx.stop_server",
        new=AsyncMock(return_value={"ok": False, "message": "Still running", "error": "SIGTERM failed: denied"}),
    ):
        r = client.post(
            f"/api/settings/network-servers/ns-test/lifecycle/stop?token={_TOKEN}"
        )
    body = r.json()
    assert body["ok"] is False and body["ref"].startswith("local-")
    assert "error" not in body
    assert f"reference={body['ref']}: SIGTERM failed: denied" in caplog.text


def test_lifecycle_unknown_provider_returns_clean_error(client, monkeypatch):
    from llm import network_discovery as _nd
    monkeypatch.setattr(
        _nd,
        "get_server",
        lambda sid: {"id": sid, "provider": "retired", "host": "127.0.0.1", "port": 5100}
        if sid == "ns-retired"
        else None,
    )
    r = client.post(
        f"/api/settings/network-servers/ns-retired/lifecycle/start?token={_TOKEN}"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "retired" in body["message"]


def test_loading_or_pinning_a_model_clears_a_failed_keep_attempt(client, monkeypatch):
    from llm import local_keep_loaded

    person = _person()
    model = "Qwen3.8-27B-oQ4e"
    monkeypatch.setitem(local_keep_loaded._FAILED, ("ns-test", model), local_keep_loaded.NOT_LOADED)
    with patch("llm.providers.omlx.load_model", new=AsyncMock(return_value={"ok": False, "message": "no"})):
        client.post("/api/settings/network-servers/ns-test/models/load", params=person, json={"model": model})
    assert local_keep_loaded.failures("ns-test") == {}

    monkeypatch.setitem(local_keep_loaded._FAILED, ("ns-test", model), local_keep_loaded.NOT_KEPT)
    with patch("llm.providers.omlx.update_model_settings", new=AsyncMock(return_value={"ok": True})):
        r = client.put(f"/api/settings/network-servers/ns-test/models/{model}/settings", params=person, json={"pinned": True})
    assert r.status_code == 200, r.text
    assert local_keep_loaded.failures("ns-test") == {}


def test_a_person_request_loads_and_unloads_a_model(client, monkeypatch):
    """The Settings screen's own request reaches the provider handler without the
    check agents get: oMLX's list is never read, so a person is never refused by it."""
    from llm import network_discovery as nd
    from llm.providers import omlx

    load = AsyncMock(return_value={"ok": True})
    unload = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(omlx, "load_model", load)
    monkeypatch.setattr(omlx, "unload_model", unload)
    monkeypatch.setattr(nd, "discover_and_notify", AsyncMock())

    check = AsyncMock()
    monkeypatch.setattr(omlx, "person_only_model", check)
    person = _person()

    r = client.post("/api/settings/network-servers/ns-test/models/load", params=person, json={"model": "m"})
    assert r.status_code == 200, r.text
    load.assert_awaited_once()
    check.assert_not_awaited()

    r = client.post("/api/settings/network-servers/ns-test/models/unload", params=person, json={"model": "m"})
    assert r.status_code == 200, r.text
    unload.assert_awaited_once()


def test_download_progress_failure_hides_exception(client, monkeypatch, caplog):
    from llm import network_endpoints
    monkeypatch.setattr(network_endpoints, "build_mgmt_base", lambda _sid: "http://localhost:5100")
    with patch("api.network_server_jobs.httpx.AsyncClient") as http:
        http.return_value.__aenter__.return_value.get = AsyncMock(side_effect=RuntimeError("raw failure"))
        response = client.get("/api/settings/network-servers/ns-test/jobs/j1", params=_auth())
    assert response.status_code == 500
    assert response.json()["detail"] == "Couldn’t read this download’s progress from the model server. Try again."
    assert "raw failure" in caplog.text


def test_download_progress_unexpected_response(client, monkeypatch):
    from llm import network_endpoints
    monkeypatch.setattr(network_endpoints, "build_mgmt_base", lambda _sid: "http://localhost:5100")
    with patch("api.network_server_jobs.httpx.AsyncClient") as http:
        http.return_value.__aenter__.return_value.get.return_value.status_code = 503
        response = client.get("/api/settings/network-servers/ns-test/jobs/j1", params=_auth())
    assert response.status_code == 502
    assert response.json()["detail"] == "The model server gave an unexpected response. Try again."


def test_model_settings_failure_hides_upstream_message(client, caplog):
    with patch("llm.providers.omlx.update_model_settings", new=AsyncMock(return_value={
        "ok": False, "status": 503, "message": "HTTP 503: upstream detail",
    })):
        response = client.put(
            "/api/settings/network-servers/ns-test/models/m/settings",
            params=_person(), json={"pinned": True},
        )
    assert response.status_code == 502
    assert response.json()["detail"] == "Couldn’t save this model’s settings. Try again."
    assert "HTTP 503: upstream detail" in caplog.text


def test_model_settings_read_returns_saved_settings(client):
    saved = {"ok": True, "settings": {"max_tokens": 32768, "pinned": True}, "thinking_default": True}
    with patch("llm.providers.omlx.get_model_settings", new=AsyncMock(return_value=saved)) as read:
        response = client.get(
            "/api/settings/network-servers/ns-test/models/org/model-4bit/settings", params=_auth(),
        )
    assert response.status_code == 200
    assert response.json() == {"settings": {"max_tokens": 32768, "pinned": True}, "thinking_default": True}
    assert read.await_args.args[1] == "org/model-4bit"


def test_model_settings_read_unknown_model_404s(client):
    missing = {"ok": False, "status": 404, "message": "Model not found: m"}
    with patch("llm.providers.omlx.get_model_settings", new=AsyncMock(return_value=missing)):
        response = client.get("/api/settings/network-servers/ns-test/models/m/settings", params=_auth())
    assert response.status_code == 404
    assert response.json()["detail"] == "Model not found: m"


def test_model_settings_read_unknown_server_404s(client):
    response = client.get("/api/settings/network-servers/ns-missing/models/m/settings", params=_auth())
    assert response.status_code == 404
    assert response.json()["detail"] == "Server not found"


def test_model_settings_read_failure_hides_upstream_message(client, caplog):
    failed = {"ok": False, "status": 502, "message": "HTTP 503: upstream detail"}
    with patch("llm.providers.omlx.get_model_settings", new=AsyncMock(return_value=failed)):
        response = client.get("/api/settings/network-servers/ns-test/models/m/settings", params=_auth())
    assert response.status_code == 502
    assert response.json()["detail"] == "Couldn’t read this model’s settings. Try again."
    assert "HTTP 503: upstream detail" in caplog.text


def test_model_settings_read_names_a_known_cause(client):
    from llm.providers.omlx_endpoints import ADMIN_KEY_NEEDED

    failed = {"ok": False, "status": 503, "message": ADMIN_KEY_NEEDED}
    with patch("llm.providers.omlx.get_model_settings", new=AsyncMock(return_value=failed)):
        response = client.get("/api/settings/network-servers/ns-test/models/m/settings", params=_auth())
    assert response.status_code == 503
    assert response.json()["detail"] == ADMIN_KEY_NEEDED


async def test_provider_model_settings_read_unknown_model_is_404():
    from llm.providers import omlx_settings

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"models": [{"id": "other", "settings": {}}]}

    with patch.object(omlx_settings, "admin_request", new=AsyncMock(return_value=_Resp())):
        result = await omlx_settings.get_model_settings({"server_id": "ns-test"}, "m")
    assert result == {"ok": False, "status": 404, "message": "Model not found: m"}


async def test_provider_model_settings_read_reports_admin_reason():
    from llm.providers import omlx_settings
    from llm.providers.omlx_endpoints import ADMIN_KEY_NEEDED, OmlxAdminError

    refused = AsyncMock(side_effect=OmlxAdminError(ADMIN_KEY_NEEDED))
    with patch.object(omlx_settings, "admin_request", new=refused):
        result = await omlx_settings.get_model_settings({"server_id": "ns-test"}, "m")
    assert result == {"ok": False, "status": 503, "message": ADMIN_KEY_NEEDED}


async def test_provider_model_settings_read_keeps_counts_and_drops_key_values():
    from llm.providers import omlx_settings

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            secret_field = "_".join(("api", "key"))
            return {"models": [{"id": "m", "thinking_default": False, "settings": {
                "max_tokens": 32768, "is_pinned": True, "ttl_seconds": 600, secret_field: "value",
            }}]}

    with patch.object(omlx_settings, "admin_request", new=AsyncMock(return_value=_Resp())):
        result = await omlx_settings.get_model_settings({"server_id": "ns-test"}, "m")
    assert result == {
        "ok": True,
        "settings": {"max_tokens": 32768, "pinned": True, "idle_timeout_seconds": 600},
        "thinking_default": False,
    }


def _auth() -> dict[str, str]:
    return dict(zip(("token",), (_TOKEN,)))


def _person() -> dict[str, str]:
    """The query of a signed-in person's request; ``_auth`` is an agent's."""
    session = "test-person-session"
    seed_account("u-person", session, kind="session")
    return dict(zip(("token",), (session,)))
