"""The shutdown drain ends a thread's detached cache warm.

The warm task outlives the request that registered it and can hold a provider
prefill open, so shutdown has to end it before the storage teardown that
follows. The test starts the warm through the production entry point, holds
its body open, and requires the drain to find and cancel it.
"""

import asyncio
from typing import Any

import pytest

from infra.background_tasks import background_tasks, drain, remaining
from tests.background_tasks_helpers import drained  # noqa: F401  (fixtures)


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


@pytest.mark.asyncio
async def test_drain_cancels_a_registered_thread_warm(drained, monkeypatch) -> None:
    from core import thread_warm

    async def blocking() -> dict[str, Any]:
        await asyncio.Event().wait()
        return {}

    monkeypatch.setattr(thread_warm.state, "_active_warm_tasks", {})
    task, started, suppression = await thread_warm.start_thread_warm(
        "thread-drain-1",
        "thread-drain-1:model-a:digest",
        blocking,
        model="model-a",
        admission_check=lambda: None,
    )
    assert started and suppression is None and task is not None
    await asyncio.sleep(0)
    warms = _tracked("thread_warm:cache_warm:thread-drain-1")
    assert len(warms) == 1, f"thread warms the keeper tracks on this loop: {warms}"
    (warm,) = warms
    assert warm is task
    assert thread_warm.state._active_warm_tasks["thread-drain-1"] is warm
    await drain()
    assert warm.cancelled(), "the thread warm survived the drain"
    assert remaining() == 0
