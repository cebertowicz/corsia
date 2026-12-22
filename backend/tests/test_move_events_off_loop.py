"""A chat's account, project or model move records its event without holding the event loop.

The analytics store has one connection lock. Here another thread holds it, and only the event loop can let it
go: an event written on the loop leaves the holder to time out instead.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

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
    with analytics.connection() as conn:
        assert conn.execute(
            "SELECT count(*) FROM product_events WHERE action = ? AND thread_id = ?", [event, THREAD],
        ).fetchone() == (1,)
