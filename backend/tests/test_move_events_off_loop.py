"""Moving a chat, running a turn and routing an event record analytics without waiting for the store.

The analytics store has one connection lock. Here another thread holds it, and only the event loop can let it
go: work that waits for its event, on the loop or on a worker thread, leaves the holder to time out instead.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import pytest

from infra.product_events import flush

THREAD = "moved-thread"


async def _account_move() -> None:
    from connections.account_moves import _post_effects

    await _post_effects({"thread_id": THREAD, "user_id": "user"})


async def _project_move() -> None:
    from thread.runtime_boundary import post_context_boundary_effects

    await post_context_boundary_effects(THREAD, user_id="user", reason="thread_context_changed")


async def _model_move() -> None:
    from thread.model_runtime import post_model_switch_effects

    await post_model_switch_effects(
        THREAD, new_model="model", user_id="user", source_harness=None, source_runtime_owner=None,
    )


@pytest.fixture
def analytics(monkeypatch, tmp_path):
    from infra import analytics_db

    monkeypatch.delenv("CORSIA_ANALYTICS_DISABLE", raising=False)
    monkeypatch.setattr(analytics_db, "ANALYTICS_DB_PATH", tmp_path / "analytics.duckdb")
    monkeypatch.setattr(analytics_db, "_conn", None)
    analytics_db.get_db()  # opened here, so the moves below wait on the lock and nothing else
    yield analytics_db
    analytics_db.close()


@pytest.fixture
def no_runtime(monkeypatch):
    async def transitioned(*_args, **_kwargs):
        return True

    async def nothing(*_args, **_kwargs):
        return {}

    monkeypatch.setattr("thread.runtime_boundary.retire_harness_continuations", nothing)
    monkeypatch.setattr("thread.model_runtime.post_account_switch_effects", nothing)
    monkeypatch.setattr("thread.model_runtime._transition_source_runtime", transitioned)
    monkeypatch.setattr("thread.model_runtime._broadcast_model_selection", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("thread.model_runtime._broadcast_model_switch_breadcrumb", nothing)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("move", "event"),
    [(_account_move, "boundary_changed"), (_project_move, "boundary_changed"), (_model_move, "switched")],
)
async def test_move_event_leaves_the_loop_free_while_analytics_is_busy(analytics, no_runtime, move, event):
    held, let_go = threading.Event(), threading.Event()
    freed_by_loop: list[bool] = []

    def hold() -> None:
        with analytics.connection():
            held.set()
            freed_by_loop.append(let_go.wait(5))

    holder = threading.Thread(target=hold)
    holder.start()
    assert await asyncio.to_thread(held.wait, 5)
    moving = asyncio.create_task(move())
    for _ in range(10):
        await asyncio.sleep(0)
    let_go.set()
    await moving
    holder.join()

    assert freed_by_loop == [True]
    await asyncio.to_thread(flush)
    with analytics.connection() as conn:
        assert conn.execute(
            "SELECT count(*) FROM product_events WHERE action = ? AND thread_id = ?", [event, THREAD],
        ).fetchone() == (1,)


async def _run_native_turn(monkeypatch, tmp_path) -> None:
    from infra.send_service import send_thread_input
    from test_event_turn_lifecycle import _native_target, _seed_event_thread_row

    from core import native_turn_runtime
    from shared_send_fixtures import _install_fake_native_context_agent
    from ws import turn as ws_turn

    async def provider(*, on_step, on_provider_response, **_kwargs):
        await on_provider_response()
        await on_step("text", {"content": "done"})
        await on_step("turn_complete", {"context_usage": None})

    _install_fake_native_context_agent(monkeypatch)
    monkeypatch.setattr(ws_turn, "make_provider_params", lambda _model: {})
    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", provider)
    monkeypatch.setattr(ws_turn, "run_post_turn_tasks", AsyncMock())
    result = await send_thread_input(
        THREAD, _seed_event_thread_row(THREAD), "work", role="system",
        metadata={"type": "context_event"}, native_mode="event", target=_native_target(),
    )
    assert result.turn_task is not None
    assert await result.turn_task is False


async def _route_owned_event(_monkeypatch, _tmp_path) -> None:
    from event_routing_helpers import mk_thread, pr_payload, register_pr, route

    from events.router import RouteOutcome

    register_pr("o/r", 1, mk_thread(THREAD))
    with patch("events.router.delivery.deliver_to_thread", return_value=True):
        result = await route("webhook.github.pr_opened", pr_payload("o/r", 1))
    assert result.outcome == RouteOutcome.ACCEPTED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("work", "expected"),
    [
        # Listing the skills records its events on a database worker (#4458).
        (_run_native_turn, {"turn": ["started", "completed"], "skill_registry": ["resolved", "context_injected"]}),
        (_route_owned_event, {"event_route": ["accepted"]}),
    ],
)
async def test_turn_and_route_finish_while_analytics_is_busy(
    isolated_db, analytics, monkeypatch, tmp_path, work, expected,
):
    held, let_go = threading.Event(), threading.Event()
    freed_by_loop: list[bool] = []

    def hold() -> None:
        with analytics.connection():
            held.set()
            freed_by_loop.append(let_go.wait(60))  # a hang guard: the turn or route sets the time

    holder = threading.Thread(target=hold)
    holder.start()
    assert await asyncio.to_thread(held.wait, 5)
    try:
        await work(monkeypatch, tmp_path)  # the whole turn or route, with every write still waiting
    finally:
        let_go.set()
        holder.join()
    await asyncio.to_thread(flush)

    assert freed_by_loop == [True]
    with analytics.connection() as conn:
        recorded = {
            category: [action for (action,) in conn.execute(
                "SELECT action FROM product_events WHERE category = ? "
                "AND coalesce(thread_id, json_extract_string(properties, '$.thread_id')) = ? ORDER BY ts",
                [category, THREAD],
            ).fetchall()]
            for category in expected
        }
    assert recorded == expected


@pytest.mark.asyncio
async def test_shutdown_waits_for_events_queued_behind_a_busy_store(analytics, monkeypatch):
    """A stop signal can end the process before the writer thread is joined, so storage teardown must wait."""
    from loguru import logger

    import app_lifecycle
    import app_shutdown_storage
    from infra.product_events import emit_product_event

    ended: list[str] = []
    monkeypatch.setattr(app_shutdown_storage, "close_documents", AsyncMock())
    monkeypatch.setattr(app_shutdown_storage, "stop_runtime_logs", lambda _logger: ended.append("logs"))
    monkeypatch.setattr("infra.db_async.shutdown", lambda: None)
    held, let_go = threading.Event(), threading.Event()

    def hold() -> None:
        with analytics.connection():
            held.set()
            let_go.wait(60)  # a hang guard

    holder = threading.Thread(target=hold)
    holder.start()
    assert await asyncio.to_thread(held.wait, 5)
    try:
        emit_product_event("shutdown", "queued", thread_id=THREAD)
        stopping = asyncio.create_task(app_shutdown_storage.finish_storage_shutdown(
            logger, None, run_cleanup_owner=app_lifecycle._run_cleanup_owner, shutdown_pool=lambda: None,
        ))
        await asyncio.sleep(0.05)
        assert ended == []  # teardown is still waiting for the event
    finally:
        let_go.set()
        holder.join()
    await stopping

    assert ended == ["logs"]
    with analytics.connection() as conn:
        assert conn.execute("SELECT count(*) FROM product_events WHERE action = 'queued'").fetchone() == (1,)


def test_an_emit_the_writer_refuses_neither_raises_nor_holds_shutdown(analytics, monkeypatch):
    from infra import product_events

    closed = ThreadPoolExecutor(max_workers=1)
    closed.shutdown()
    monkeypatch.setattr(product_events, "_writer", closed)

    product_events.emit_product_event("turn", "completed", thread_id=THREAD)
    product_events.flush()
