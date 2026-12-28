"""Who may see, set up and remove the relay connection, and what each call does."""
from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from loguru import logger

from api.relay import router
from auth_fixtures import OTHER_USER, OWNER_USER
import infra.relay_key as relay_key
from infra import accounts, config, relay_client, relay_settings
from infra.corsia_agent import set_corsia_agent
from infra.database import get_db
from infra.internal_principal import internal_request
from tests.event_routing_helpers import mk_thread

AGENT, CORSIA, CONDUCTOR, THEIRS = "agent-1", "corsia-1", "conductor-1", "their-agent"
URL = "/api/relay/connection"
BODY = {"address": "ws://127.0.0.1:9/v1/connect", "agent_thread_id": AGENT}  # nothing listens on port 9


@pytest_asyncio.fixture
async def api(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_ROOT", tmp_path / "state")
    for thread in (AGENT, CORSIA, CONDUCTOR, THEIRS):
        mk_thread(thread)
    db = get_db()
    db.execute("UPDATE threads SET user_id=?", (OWNER_USER,))
    db.execute("UPDATE threads SET user_id=? WHERE id=?", (OTHER_USER, THEIRS))
    db.commit()
    db.close()
    set_corsia_agent(CORSIA)
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client
    await relay_client.client.stop()


def bearer(kind: str = "session", user: str = OWNER_USER) -> dict[str, str]:
    return {"Authorization": "Bearer " + accounts.issue_token(user, kind=kind)[0]}


async def test_a_person_sets_up_reads_and_removes_the_connection(api) -> None:
    logged: list[str] = []
    sink = logger.add(logged.append, level="INFO", format="{message}")  # where the server prints from
    who = bearer()
    assert (await api.get(URL, headers=who)).json() == {"configured": False}
    made = (await api.put(URL, headers=who, json=BODY)).json()
    assert made["public_key"] == relay_key.public_half(relay_key.load()) and made["address"] == BODY["address"]
    seen = (await api.get(URL, headers=who)).text
    assert str(relay_key._path()) not in seen and "PRIVATE" not in seen and made["public_key"] in seen
    again = (await api.put(URL, headers=who, json=BODY)).json()
    assert again["public_key"] == made["public_key"]
    assert (await api.delete(URL, headers=who)).json() == {"configured": False}
    assert not relay_key._path().exists() and relay_settings.saved() is None and relay_client.client.state == "off"
    for word in ("saved", "removed"):
        assert f"relay connection {word} by person {OWNER_USER}: address={BODY['address']} agent={AGENT}" in "".join(logged)
    logger.remove(sink)


async def test_the_corsia_agent_may_and_every_other_caller_may_not(api) -> None:
    with internal_request(OWNER_USER, CORSIA):
        assert (await api.put(URL, json=BODY)).status_code == 200
    for method in ("GET", "PUT", "DELETE"):
        for thread in (AGENT, CONDUCTOR):
            with internal_request(OWNER_USER, thread):
                assert (await api.request(method, URL, json=BODY)).status_code == 403
        for kind in sorted(set(accounts.TOKEN_KINDS) - {"session"}):
            assert (await api.request(method, URL, json=BODY, headers=bearer(kind))).status_code == 403
        assert (await api.request(method, URL, json=BODY)).status_code == 401
        in_url = bearer()["Authorization"].removeprefix("Bearer ")
        assert (await api.request(method, URL, json=BODY, params={"token": in_url})).status_code == 401
    assert relay_settings.saved().agent_thread_id == AGENT


@pytest.mark.parametrize("change", [
    {"address": "https://relay.example.com"}, {"agent_thread_id": THEIRS}, {"agent_thread_id": "nobody"},
    {"agent_thread_id": None}, {"agent_thread_id": 3},
])
async def test_a_bad_address_or_someone_elses_agent_saves_nothing(api, change) -> None:
    assert (await api.put(URL, headers=bearer(), json={**BODY, **change})).status_code == 400
    assert relay_settings.saved() is None and not relay_key._path().exists()


async def test_a_lost_key_is_reported_and_never_replaced(api) -> None:
    who = bearer()
    await api.put(URL, headers=who, json=BODY)
    relay_key.remove()
    assert (await api.put(URL, headers=who, json=BODY)).status_code == 409
    assert not relay_key._path().exists()
    seen = (await api.get(URL, headers=who)).json()
    assert seen["configured"] and seen["public_key"] is None
    await api.delete(URL, headers=who)
    assert (await api.put(URL, headers=who, json=BODY)).status_code == 200


async def test_a_saved_form_this_version_does_not_know_can_be_removed(api) -> None:
    from infra.settings import get_setting, set_setting

    set_setting(relay_settings.SETTING, {"other": 1})
    assert (await api.get(URL, headers=bearer())).json() == {"configured": False}
    assert (await api.delete(URL, headers=bearer())).status_code == 200
    assert get_setting(relay_settings.SETTING) is None
