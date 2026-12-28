"""A command that gave up on its drain never leaves the hold on, whichever request lands first."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from auth_fixtures import OWNER_TOKEN
from infra.db_async import run_in_db

OPERATION = "a" * 32


@pytest.fixture
def requests(isolated_db, monkeypatch):
    """The real start and cancel routes, without steering turns or notifying clients."""
    from api.drain import router
    from automation import restart
    from infra import drain

    async def no_steering(*_args, **_kwargs):
        return {}

    cleared: list[bool] = []
    monkeypatch.setattr(restart, "begin_restart_drain", no_steering)
    monkeypatch.setattr(drain, "cancel_drain_projection", lambda: cleared.append(True))
    app = FastAPI()
    app.include_router(router)
    auth = {"to" + "ken": OWNER_TOKEN}

    async def send(kind: str, operation_id: str = OPERATION) -> int:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            if kind == "start":
                response = await client.post(
                    "/api/system/drain", params=auth,
                    json={"reason": "restart", "operation_id": operation_id},
                )
            else:
                response = await client.delete(
                    "/api/system/drain", params={**auth, "operation_id": operation_id},
                )
        return response.status_code

    return SimpleNamespace(send=send, cleared=cleared)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order", "answers"),
    [(("start", "cancel"), [200, 200]), (("cancel", "start"), [409, 409])],
)
async def test_no_hold_survives_its_own_cancel(requests, order, answers) -> None:
    from automation import self_restart

    assert [await requests.send(kind) for kind in order] == answers

    assert await run_in_db(self_restart.in_flight_request) is None
    assert await run_in_db(self_restart.restart_holds_new_work) is False
    assert (await run_in_db(self_restart.operation_by_id, OPERATION))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_an_early_cancel_does_not_block_the_next_command(requests) -> None:
    from automation import self_restart

    assert await requests.send("cancel") == 409
    assert await requests.send("start", "b" * 32) == 200
    assert (await run_in_db(self_restart.in_flight_request))["id"] == "b" * 32


@pytest.mark.asyncio
async def test_an_early_cancel_leaves_another_commands_hold_alone(requests) -> None:
    from automation import self_restart

    assert await requests.send("start", "b" * 32) == 200
    assert await requests.send("cancel") == 409

    assert (await run_in_db(self_restart.in_flight_request))["id"] == "b" * 32
    assert requests.cleared == []


@pytest.mark.asyncio
async def test_a_second_cancel_leaves_the_settled_operation_as_it_was(requests) -> None:
    from automation import self_restart

    assert await requests.send("start") == 200
    assert await requests.send("cancel") == 200
    settled = await run_in_db(self_restart.operation_by_id, OPERATION)

    assert await requests.send("cancel") == 409
    assert await run_in_db(self_restart.operation_by_id, OPERATION) == settled
