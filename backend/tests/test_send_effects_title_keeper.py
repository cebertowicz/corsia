"""The accepted-send title effect runs under the shared background-task keeper."""

import asyncio

import pytest

from infra import send_effects
from infra.background_tasks import background_tasks, drain, remaining


@pytest.fixture
async def drained():
    """Drain whatever this test tracked, so the process keeper is left as found."""
    yield
    for task in tuple(background_tasks):
        if not task.done():
            task.cancel()
    await drain()


@pytest.mark.asyncio
async def test_drain_cancels_the_accepted_send_title_task(drained, monkeypatch) -> None:
    import ws.post_turn as post_turn

    started = asyncio.Event()

    async def blocking(*_args) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(post_turn, "start_title_early", blocking)
    send_effects._schedule_title_effect("title-keeper-1", {"user_id": "user-1"}, "input-1")
    await asyncio.wait_for(started.wait(), timeout=2.0)

    title = send_effects._ACCEPTED_TITLE_TASKS["title-keeper-1"]
    assert title in background_tasks
    assert title.get_name() == "send_effects:title:title-keeper-1"

    # A second accepted send for the same thread joins the running task.
    send_effects._schedule_title_effect("title-keeper-1", {"user_id": "user-1"}, "input-2")
    assert send_effects._ACCEPTED_TITLE_TASKS["title-keeper-1"] is title

    await drain()
    assert title.cancelled()
    assert remaining() == 0
    assert "title-keeper-1" not in send_effects._ACCEPTED_TITLE_TASKS


@pytest.mark.asyncio
async def test_a_failed_title_task_is_logged_once_by_the_keeper(drained, monkeypatch) -> None:
    import ws.post_turn as post_turn
    from loguru import logger

    async def failing(*_args) -> None:
        raise RuntimeError("title model unavailable")

    errors: list[str] = []
    sink = logger.add(lambda message: errors.append(str(message)), level="ERROR")
    try:
        monkeypatch.setattr(post_turn, "start_title_early", failing)
        send_effects._schedule_title_effect("title-keeper-2", {"user_id": "user-1"}, "input-1")
        title = send_effects._ACCEPTED_TITLE_TASKS["title-keeper-2"]
        await asyncio.gather(title, return_exceptions=True)
        await asyncio.sleep(0)  # let both done callbacks run
    finally:
        logger.remove(sink)

    assert len(errors) == 1
    assert "send_effects:title:title-keeper-2" in errors[0]
    assert "title-keeper-2" not in send_effects._ACCEPTED_TITLE_TASKS
