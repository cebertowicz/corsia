from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth_fixtures import OWNER_SESSION_TOKEN, OWNER_TOKEN


def _client() -> TestClient:
    from api.system import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_security_alert_requires_an_authenticated_user(isolated_db):
    with _client() as client:
        anonymous = client.get("/api/security/alert")
        authenticated = client.get(
            "/api/security/alert",
            headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        )

    assert anonymous.status_code == 401
    assert authenticated.status_code == 200


def _plant_alert(tmp_path, monkeypatch):
    from infra import config

    monkeypatch.setattr(config, "STATE_ROOT", tmp_path)
    alert = tmp_path / "security" / "ALERT"
    alert.parent.mkdir()
    alert.write_text('{"vulns": 1, "errors": 0}')
    return alert


def test_only_the_signed_in_person_dismisses_the_security_alert(isolated_db, tmp_path, monkeypatch):
    alert = _plant_alert(tmp_path, monkeypatch)
    with _client() as client:
        anonymous = client.delete("/api/security/alert")
        in_address = client.delete("/api/security/alert", params={"token": OWNER_TOKEN})
        in_header = client.delete("/api/security/alert", headers={"Authorization": f"Bearer {OWNER_TOKEN}"})

    assert [anonymous.status_code, in_address.status_code, in_header.status_code] == [401, 403, 403]
    assert alert.exists()


def test_the_web_apps_dismiss_call_removes_the_alert(isolated_db, tmp_path, monkeypatch):
    alert = _plant_alert(tmp_path, monkeypatch)
    with _client() as client:
        dismissed = client.delete("/api/security/alert", params={"token": OWNER_SESSION_TOKEN})
        again = client.delete("/api/security/alert", headers={"Authorization": f"Bearer {OWNER_SESSION_TOKEN}"})

    assert (dismissed.status_code, dismissed.json()) == (200, {"ok": True})
    assert again.status_code == 200, "dismissing an alert that is already gone is not an error"
    assert not alert.exists()
