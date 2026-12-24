"""A delegated Codex worker whose Turn fails to start tells the agent that asked for it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from codex_runtime_fixtures import _codex_target, _make_mock_app_session, _reset_runtime
from tests.child_parent_notice_helpers import delegated, wakes

pytestmark = pytest.mark.asyncio


@pytest.fixture
def worker(isolated_db, monkeypatch):
    """A parent waiting on a Codex worker whose admitted Turn is bound to a live handle."""
    from infra.database import get_db
    from infra.thread_driver import admit_input
    from plans import public
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    _reset_runtime()
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-1','Project','t','t')")
    for thread_id, spawned_by in (("parent", None), ("worker", "parent")):
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at) "
            "VALUES (?,'user-1','project-1',?,'native/model','t','t')", (thread_id, spawned_by))
    db.commit()
    delegated(db)
    admitted = admit_input("worker", role="user", content="work", intent="apply_now", message_id="input",
                           turn_id="turn", boot_epoch="boot", admitted_at="t", db=db)
    db.commit()
    live = codex_runtime._LiveCodex(
        codex_thread_id="provider-worker", session=_make_mock_app_session("provider-worker"),
        parent_thread_id=None, name="codex", catalog_model_id="codex/gpt-5-codex",
        corsia_turn=admitted.batch.identity)
    codex_runtime._LIVE.put("worker", live)
    driven: list[str] = []

    async def drive(threads):
        assert _status(db) == "error"
        driven.extend(threads)

    monkeypatch.setattr(public, "drive_threads", drive)
    monkeypatch.setattr(codex_turn_spawn, "_fence_exact_live", AsyncMock(return_value=True))
    yield SimpleNamespace(db=db, live=live, driven=driven)
    db.close()
    _reset_runtime()


def _status(db) -> str:
    return db.execute("SELECT status FROM active_turns WHERE id='turn'").fetchone()[0]


async def _fail_start(worker, error):
    """Fail the start as the runtime does, then drive what the ended Turn released."""
    from core import turn_core
    from subagents import codex_runtime
    from subagents import codex_turn_spawn

    lock = codex_runtime._LIVE.lock("worker")
    with pytest.raises(codex_runtime.CommittedTerminalFailure) as raised:
        async with lock:
            await codex_turn_spawn._finish_failed_app_server_spawn(
                "worker", worker.live, worker.live.session, error, MagicMock(),
                db=None, held_lock=lock, terminalize=True)
    await turn_core.drive_turn_settlement(raised.value.settlement)


async def test_failed_start_tells_the_parent_once_with_the_reason(worker):
    await _fail_start(worker, ValueError("start refused"))

    assert _status(worker.db) == "error"
    told = wakes(worker.db)
    assert len(told) == 1 and "start refused" in told[0]["content"]
    assert worker.driven == ["parent"]


async def test_cancelled_start_tells_the_parent_nothing(worker):
    await _fail_start(worker, asyncio.CancelledError())

    assert _status(worker.db) == "cancelled"
    assert wakes(worker.db) == [] and worker.driven == []


async def test_failed_start_with_a_message_waiting_tells_the_parent_nothing(worker, monkeypatch):
    """The waiting message becomes the worker's next Turn, so the worker has not stopped."""
    from infra import thread_execution
    from infra.thread_driver import admit_input

    next_turn = AsyncMock()
    monkeypatch.setattr(thread_execution, "drive_claimed_batch", next_turn)
    admit_input("worker", role="user", content="more", intent="apply_now", message_id="next",
                turn_id="unused", boot_epoch="boot", admitted_at="t", db=worker.db)
    worker.db.commit()

    await _fail_start(worker, ValueError("start refused"))

    assert _status(worker.db) == "error"
    next_turn.assert_awaited_once()
    assert wakes(worker.db) == [] and worker.driven == []


async def test_unproven_delivery_is_not_reported_as_a_failed_start(worker):
    worker.live.input_delivery_unproven = True

    await _fail_start(worker, ValueError("connection lost"))

    assert _status(worker.db) == "error"
    assert wakes(worker.db) == [] and worker.driven == []


@pytest.mark.parametrize(("error", "told"), [(RuntimeError("replacement refused"), 1),
                                             (asyncio.CancelledError(), 0)])
async def test_failed_checkpoint_replacement_tells_the_parent(worker, monkeypatch, error, told):
    from core import turn_core
    from subagents import codex_live_fence, codex_runtime, codex_turn_transitions

    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_a, **_k: _codex_target())
    monkeypatch.setattr(codex_live_fence, "_fence_exact_live", AsyncMock(return_value=True))
    monkeypatch.setattr(codex_runtime, "_spawn_turn", AsyncMock(side_effect=error))
    lock = codex_runtime._LIVE.lock("worker")
    with pytest.raises(codex_runtime.CommittedTerminalFailure) as raised:
        async with lock:
            await codex_turn_transitions.resume_same_turn_after_checkpoint_locked(
                "worker", worker.live, None, current_user_text="continue", held_lock=lock)
    await turn_core.drive_turn_settlement(raised.value.settlement)

    assert len(wakes(worker.db)) == told
    assert worker.driven == ["parent"] * told
