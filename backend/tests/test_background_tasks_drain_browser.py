"""The shutdown drain ends the browser websocket's detached work.

Each test starts the work through the entry point production uses, holds its body
open, and requires the drain to find and cancel it.
"""

import asyncio

import pytest

from infra.background_tasks import drain, remaining
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, _tracked, drained  # noqa: F401  (fixtures)


@pytest.mark.asyncio
async def test_drain_cancels_the_pane_stats_ticker(drained, monkeypatch) -> None:
    from ws import browser_pane_stats as stats_module

    started = asyncio.Event()

    async def blocking() -> None:  # Stands in for _tick(), which takes no parameters.
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(stats_module, "_tick", blocking)
    stats = stats_module.PaneStats("drain-thread", "unknown")
    stats_module.start(stats)
    await asyncio.wait_for(started.wait(), _HANG_GUARD_SECONDS)
    tickers = _tracked("browser_pane_stats:tick")
    assert len(tickers) == 1, f"pane stats tickers the keeper tracks on this loop: {tickers}"
    (ticker,) = tickers
    await drain()
    assert ticker.cancelled(), "the pane stats ticker survived the drain"
    assert remaining() == 0
    stats_module.stop(stats)  # Leaves the module's _ticker and _active as the other tests find them.


@pytest.mark.asyncio
async def test_drain_cancels_a_page_command_runner(drained, monkeypatch) -> None:
    from ws import browser_stream

    entered = asyncio.Event()

    async def blocking(thread_id: str, connection_token: str, data: dict) -> dict:
        # Stands in for _navigate(), which the running runner awaits inside _run_pending.
        entered.set()
        await asyncio.Event().wait()
        return {}

    monkeypatch.setattr(browser_stream, "_navigate", blocking)
    browser_stream._request_navigate("drain-thread", "token", {"url": "https://example.test/"}, lambda message: None)
    await asyncio.wait_for(entered.wait(), _HANG_GUARD_SECONDS)
    runners = _tracked("browser_stream:run_pending:drain-thread")
    assert len(runners) == 1, f"page-command runners the keeper tracks on this loop: {runners}"
    (runner,) = runners
    await drain()
    assert runner.cancelled(), "the page-command runner survived the drain"
    assert remaining() == 0
    browser_stream._runners.pop("drain-thread", None)  # Leaves the module's registry as the other tests find it.
