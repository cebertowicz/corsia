"""A send whose claim holds only inputs queued before it (#5472).

A claim takes the oldest queued inputs that share a model. A pending model switch, or a held
input, can end it before the sent input. Those earlier inputs run on the model they were queued
for, and the send answers about its own input. Only the provider call is replaced.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from infra.send_types import InboxQueuedInput, SendResult
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401
from tests.test_shutdown_keeps_claimed_input import THREAD, thread  # noqa: F401

# kind: (catalog id, harness, provider)
MODELS = {
    "native": ("native/test", "native", "anthropic"),
    "local": ("omlx/test", "native", "omlx"),
    "claude-code": ("claude-code/opus", "claude-code", "anthropic"),
    "codex": ("codex/gpt-5-codex", "codex", "openai"),
}


@pytest.fixture
def db(thread, drained):  # noqa: F811
    from infra.database import get_db
    from vendor_account_fixtures import signed_in_default

    connection = get_db()
    connection.executemany(
        "INSERT OR IGNORE INTO models (id,harness,provider,provider_model_id,litellm_model,display_name,"
        "backend,source,enabled,available,context_window,metadata_json,created_at,updated_at) "
        "VALUES (?,?,?,'test',?,'Test','api','test',1,1,200000,'{}','t','t')",
        [(model, harness, provider, model) for model, harness, provider in MODELS.values()],
    )
    connection.commit()
    for vendor in ("claude-code", "codex"):
        signed_in_default(vendor, db=connection, models=(MODELS[vendor][0],))
    yield connection
    connection.close()


@pytest.fixture
def ran(monkeypatch):
    """Each Turn that reached the provider call: its inputs, in order, and the model it ran on."""
    from infra import thread_execution

    prepare = thread_execution._prepare_batch
    inputs: dict[str, list[str]] = {}
    turns: list[tuple[list[str], str]] = []

    async def note_inputs(batch, **kwargs):
        inputs[batch.turn_id] = [item.message_id for item in batch.items if item.role == "user"]
        return await prepare(batch, **kwargs)

    async def call_provider(_provider, context):
        from core.turn_core import settle_turn_terminal

        identity = context.preadmitted_turn
        turns.append((inputs[identity.turn_id], context.target.catalog_id))
        await context.settle_delivery()
        asyncio.get_running_loop().call_soon(
            lambda: asyncio.ensure_future(settle_turn_terminal(identity.turn_id, "completed", None)))
        return "session", None, identity

    monkeypatch.setattr("infra.send_effects.run_batch_accepted_effects", AsyncMock())
    monkeypatch.setattr("infra.send_effects._schedule_title_effect", lambda *_args: None)
    monkeypatch.setattr(thread_execution, "_prepare_batch", note_inputs)
    monkeypatch.setattr("infra.send_dispatch.dispatch", call_provider)
    return turns


def _queue_earlier(db, model: str) -> None:
    from infra.input_admission import accept_thread_input

    db.execute("UPDATE threads SET model=? WHERE id=?", (model, THREAD))
    accept_thread_input(
        THREAD, role="user", content="first", intent="apply_now", message_id="earlier", db=db)
    db.commit()


def _ask_to_switch(model: str) -> None:
    from infra.model_switches import request_switch

    request_switch(THREAD, model, operation_id="switch-1", requested_at="t2", user_id="user-1")


async def _send(db):
    from infra.send_service import send_thread_input

    row = dict(db.execute("SELECT * FROM threads WHERE id=?", (THREAD,)).fetchone())
    return await asyncio.wait_for(
        send_thread_input(THREAD, row, "second", input_id="mine", native_mode="event"), _HANG_GUARD_SECONDS)


async def _states(db, **expected: str) -> None:
    """Wait until each named input has the state expected of it."""
    def read() -> dict[str, str]:
        rows = db.execute("SELECT id,delivery_state FROM messages WHERE thread_id=? AND role='user'", (THREAD,))
        return {str(row[0]): str(row[1]) for row in rows}

    for _ in range(200):
        if read() == expected:
            return
        await asyncio.sleep(0.02)
    assert read() == expected


def _fail_earlier(monkeypatch) -> None:
    from infra import thread_execution

    prepare = thread_execution._prepare_batch

    async def fail(batch, **kwargs):
        if batch.items[0].message_id == "earlier":
            raise RuntimeError("the earlier input's own failure")
        return await prepare(batch, **kwargs)

    monkeypatch.setattr(thread_execution, "_prepare_batch", fail)


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "destination"), [
    ("native", "claude-code"), ("claude-code", "codex"), ("codex", "local"), ("local", "native"),
])
async def test_an_earlier_input_keeps_its_model_through_a_switch(db, ran, source, destination):
    old, new = MODELS[source][0], MODELS[destination][0]
    _queue_earlier(db, old)
    _ask_to_switch(new)

    answer = await _send(db)

    assert isinstance(answer, InboxQueuedInput)
    assert answer.receipt.message_id == "mine"
    await _states(db, earlier="delivered", mine="delivered")
    assert ran == [(["earlier"], old), (["mine"], new)]


@pytest.mark.asyncio
async def test_an_earlier_inputs_failure_is_not_the_answer_to_this_send(db, ran, monkeypatch):
    _queue_earlier(db, MODELS["claude-code"][0])
    _ask_to_switch(MODELS["codex"][0])
    _fail_earlier(monkeypatch)

    answer = await _send(db)

    assert isinstance(answer, InboxQueuedInput)
    assert answer.receipt.message_id == "mine"
    await _states(db, earlier="failed", mine="delivered")
    assert ran == [(["mine"], MODELS["codex"][0])]


@pytest.mark.asyncio
async def test_a_send_behind_a_held_input_is_answered_as_queued(db, ran):
    """No switch: the held input ends the claim, so the sent one is still waiting."""
    from infra.input_admission import accept_thread_input

    _queue_earlier(db, MODELS["claude-code"][0])
    accept_thread_input(THREAD, role="user", content="held", intent="apply_now", message_id="held", db=db)
    db.execute("UPDATE messages SET write_outcome='proved_no_write',delivery_error='held' WHERE id='held'")
    db.commit()

    answer = await _send(db)

    assert isinstance(answer, InboxQueuedInput)
    assert answer.receipt.message_id == "mine"
    await _states(db, earlier="delivered", held="queued", mine="queued")
    assert ran == [(["earlier"], MODELS["claude-code"][0])]


@pytest.mark.asyncio
async def test_a_cancelled_send_still_lets_its_own_input_run(db, ran, monkeypatch):
    from infra import thread_execution

    _queue_earlier(db, MODELS["claude-code"][0])
    _ask_to_switch(MODELS["codex"][0])
    prepare = thread_execution._prepare_batch
    started = asyncio.Event()

    async def hold_earlier(batch, **kwargs):
        if batch.items[0].message_id == "earlier":
            started.set()
            await asyncio.sleep(_HANG_GUARD_SECONDS)
        return await prepare(batch, **kwargs)

    monkeypatch.setattr(thread_execution, "_prepare_batch", hold_earlier)
    send = asyncio.create_task(_send(db))
    await asyncio.wait_for(started.wait(), _HANG_GUARD_SECONDS)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await send

    await _states(db, earlier="cancelled", mine="delivered")
    assert ran == [(["mine"], MODELS["codex"][0])]


@pytest.mark.asyncio
async def test_a_send_that_shares_the_turn_is_answered_with_its_result(db, ran):
    """No switch and nothing held: one Turn takes both inputs, and it is this send's own."""
    _queue_earlier(db, MODELS["claude-code"][0])

    answer = await _send(db)

    assert isinstance(answer, SendResult)
    assert answer.message_id == "mine"
    await _states(db, earlier="delivered", mine="delivered")
    assert ran == [(["earlier", "mine"], MODELS["claude-code"][0])]
