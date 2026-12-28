"""A too-big ``corsia_api`` answer names the query parameters its route takes."""
from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, Query

from infra.database import get_db
from tests.test_measurement_api import _seed_thread
from tools import corsia_api
from tools.corsia_api import ApiCallError, _scope, call_application

TODAY = "Response exceeds the native tool size limit; request a smaller page or summary"


def _paging(cursor: str = "made-up-default", token: str = Query(None)):
    return cursor


@pytest.fixture(autouse=True)
def tiny_limit(isolated_db, monkeypatch):
    monkeypatch.setattr(corsia_api, "MAX_RESPONSE_BYTES", 8)


async def _refusal(app, path, query) -> str:
    scope, payload = _scope("GET", path, query, None)
    with pytest.raises(ApiCallError) as raised:
        await call_application(app, scope, payload, "steve", "made-up-actor")
    return str(raised.value)


def _answer():
    return {"rows": "x" * 64}


@pytest.mark.asyncio
async def test_the_kpi_route_names_its_parameters():
    from main import app

    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    _seed_thread(db, "made-up-actor", project_id="p", agent=True)
    db.commit()
    db.close()
    query = {"project": "p", "agent": "made-up-actor", "timezone": "UTC"}

    assert await _refusal(app, "/api/measurement/agent-kpis", query) == (
        TODAY + ". This route accepts: project, agent, timezone, grain, summary")


@pytest.mark.asyncio
async def test_a_route_with_no_parameters_keeps_todays_text():
    app = FastAPI()
    app.get("/api/made-up")(_answer)

    assert await _refusal(app, "/api/made-up", {"surprise": "made-up-value"}) == TODAY


@pytest.mark.asyncio
async def test_only_names_a_caller_can_send_are_listed_as_they_are_sent():
    app = FastAPI()

    @app.get("/api/made-up/{item}")
    def listed(item: str, zone_name: str = Query("made-up-zone", alias="timezone"),
               token: str = Query(None), page: str = Depends(_paging)):
        return _answer()

    text = await _refusal(app, "/api/made-up/one", {"timezone": "made-up-value", "cursor": "made-up-cursor"})

    assert text == TODAY + ". This route accepts: timezone, cursor"
