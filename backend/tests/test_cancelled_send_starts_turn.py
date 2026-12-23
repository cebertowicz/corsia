"""#2559: a send cancelled after its admission commits must not strand the Turn it created."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401
from tests.test_shutdown_keeps_claimed_input import THREAD, _running_turn, _state, thread  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("window", ["committing", "publishing"])
async def test_send_cancelled_after_admission_still_starts_its_turn(
    thread, monkeypatch, drained, window,  # noqa: F811
):
    from infra import input_preparation, send_service

    reached, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    started = asyncio.Queue()

    async def execute(batch, **_kwargs):
        started.put_nowait(batch.identity.turn_id)

    monkeypatch.setattr(send_service, "execute_claimed_batch", execute)
    if window == "committing":
        real_admit = input_preparation.admit_input

        def admit(*args, **kwargs):
            admission = real_admit(*args, **kwargs)
            loop.call_soon_threadsafe(reached.set)
            release.wait(_HANG_GUARD_SECONDS)
            return admission

        monkeypatch.setattr(input_preparation, "admit_input", admit)
    else:
        real_publish = send_service.publish_accepted_admission

        async def publish(*args, **kwargs):
            reached.set()
            await asyncio.to_thread(release.wait, _HANG_GUARD_SECONDS)
            return await real_publish(*args, **kwargs)

        monkeypatch.setattr(send_service, "publish_accepted_admission", publish)

    send = asyncio.create_task(send_service.send_thread_input(
        THREAD, thread, "hello", native_mode="delegation", idempotency_key="sent",
    ))
    try:
        await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
        send.cancel()
        await asyncio.sleep(0.05)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await send
    assert _state()[1] == ["running"]
    assert await asyncio.wait_for(started.get(), _HANG_GUARD_SECONDS) == _running_turn()
    assert started.empty()
