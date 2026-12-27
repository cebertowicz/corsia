"""The chat's row reaches ``deliver_to_thread`` without a read on the event loop.

Two contracts, one per shape of caller. A caller with no supplied row gets the
read on the database pool, never on the loop — the shape every non-router
caller takes. A routed delivery, which hands its row over from the router's
preparation job, makes no read of its own and reaches ``send_thread_input``
before its first suspension, so the stretch from the preparation gate to the
admission submit stays exactly as it was and two deliveries to one chat keep
their order.

Each test records ``threading.get_ident()`` or drives the coroutine by hand;
neither asserts a wall-clock time.
"""

from __future__ import annotations

import asyncio
import threading

import pytest


@pytest.mark.asyncio
async def test_thread_row_read_runs_off_the_loop(monkeypatch):
    from events import delivery

    loop_thread = threading.get_ident()
    read_on: list[int] = []

    def record_read_thread(thread_id, db=None):
        read_on.append(threading.get_ident())
        return None  # unavailable: the delivery refuses, exactly as it does today

    # Patch the name where deliver_to_thread looks it up.
    monkeypatch.setattr(delivery, "get_thread", record_read_thread)

    result = await delivery.deliver_to_thread(
        "thread-1", "webhook.github.pr_opened", "Summary: one",
    )

    assert result is False  # the row read, the check, the log line and the refusal all still happen
    assert read_on, "deliver_to_thread read no thread row"
    assert all(ident != loop_thread for ident in read_on), (
        "the thread-row read ran on the event-loop thread"
    )


@pytest.mark.asyncio
async def test_routed_delivery_with_row_reaches_send_before_first_suspension(monkeypatch):
    from events import delivery

    def fail_read(*_args, **_kwargs):
        raise AssertionError("a routed delivery made a read of its own")

    monkeypatch.setattr(delivery, "get_thread", fail_read)

    entered: list[str] = []

    async def fake_send(thread_id, thread_row, content, **_kwargs):
        entered.append(thread_id)
        await asyncio.get_running_loop().create_future()  # never resolves

    monkeypatch.setattr(delivery, "send_thread_input", fake_send)

    coro = delivery.deliver_to_thread(
        "thread-1", "webhook.github.pr_opened", "Summary: one",
        thread_row={"id": "thread-1", "lifecycle_state": "active"},
    )
    try:
        coro.send(None)  # the synchronous drive: no loop scheduling in between
        assert entered == ["thread-1"], (
            "the routed delivery suspended before reaching send_thread_input"
        )
    finally:
        coro.close()