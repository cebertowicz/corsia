"""A delegated Claude Code worker whose Turn fails to start tells the agent that asked for it."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.child_parent_notice_helpers import delegated, wakes

pytestmark = pytest.mark.asyncio

FROM_PARENT = {"sender_kind": "agent", "from_thread": "parent"}


@pytest.fixture
def worker(isolated_db, monkeypatch):
    """A parent waiting on a Claude Code worker whose admitted Turn is bound to a live handle."""
    from infra.database import get_db
    from infra.input_writes import begin_batch_write
    from infra.thread_driver import admit_input
    from plans import public
    from subagents import cc_accept

    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project-1','Project','t','t')")
    for thread_id, spawned_by in (("parent", None), ("worker", "parent")):
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at) "
            "VALUES (?,'user-1','project-1',?,'native/model','t','t')", (thread_id, spawned_by))
    db.commit()
    delegated(db)
    admitted = admit_input("worker", role="user", content="work", intent="apply_now", message_id="input",
                           turn_id="turn", boot_epoch="boot", admitted_at="t", metadata=FROM_PARENT, db=db)
    db.commit()
    begin_batch_write(admitted.batch, attempt_id="attempt", started_at="t", db=db)
    db.commit()
    live = MagicMock()
    live.corsia_turn = admitted.batch.identity
    live.turn_terminal = live.resume_verdict = None
    live.event_lock = asyncio.Lock()
    live.checkpoint_wait_scope.stop_requested = False
    driven: list[str] = []

    async def drive(threads):
        assert _status(db) != "running", "the parent is driven only after the worker's Turn has ended"
        driven.extend(threads)

    monkeypatch.setattr(public, "drive_threads", drive)
    monkeypatch.setattr(cc_accept, "consume_and_attach_terminal_context_usage", AsyncMock())
    return SimpleNamespace(db=db, live=live, identity=admitted.batch.identity, driven=driven)


@pytest.fixture
def next_turn(monkeypatch):
    from infra import thread_execution

    driven = AsyncMock()
    monkeypatch.setattr(thread_execution, "drive_claimed_batch", driven)
    return driven


def _status(db) -> str:
    return db.execute("SELECT status FROM active_turns WHERE id='turn'").fetchone()[0]


async def _send(worker, error):
    """Send the claimed message to a session that refuses it before writing anything."""
    from infra.input_writes import settle_batch_write
    from subagents import cc_accept

    async def settle_message(outcome, detail):
        settle_batch_write("attempt", outcome="proved_no_write", error=detail,
                           no_write_state="cancelled" if outcome == "cancelled" else "failed")

    worker.live.session.feed = AsyncMock(side_effect=error)
    await cc_accept._feed_frame(
        "worker", worker.live, SimpleNamespace(turn_text="work"), cc_accept._DeliveryObservation(None),
        settle_delivery=None, settle_delivery_terminal=settle_message, identity=worker.identity,
        bcast=MagicMock(), media_projection=None)


async def _fail_start(worker, error):
    """Fail the start as the runtime does, then drive what the ended Turn released."""
    from core import turn_core
    from subagents.cc_process_exit import _CommittedTerminalFailure

    with pytest.raises(_CommittedTerminalFailure) as raised:
        await _send(worker, error)
    await turn_core.drive_turn_settlement(raised.value.settlement)


def _wait_behind(worker):
    """Queue a message behind the running Turn; it becomes the worker's next one."""
    from infra.thread_driver import admit_input

    admit_input("worker", role="user", content="more", intent="apply_now", message_id="next",
                turn_id="unused", boot_epoch="boot", admitted_at="t", metadata=FROM_PARENT, db=worker.db)
    worker.db.commit()


async def test_failed_start_tells_the_parent_once_with_the_reason(worker):
    await _fail_start(worker, ValueError("start refused"))

    assert _status(worker.db) == "error"
    told = wakes(worker.db)
    assert len(told) == 1 and "start refused" in told[0]["content"]
    assert worker.driven == ["parent"]


async def test_start_that_fails_after_a_refused_resume_tells_the_parent_once(worker):
    """The resume's verdict decides first; when it finds no way on, the same failure is reported."""
    from core import turn_core
    from subagents.cc_process_exit import _CommittedTerminalFailure
    from subagents.cc_runtime_errors import ResumeVerdictOwnsWrite

    worker.live.resume_verdict = asyncio.get_running_loop().create_future()
    with pytest.raises(ResumeVerdictOwnsWrite) as owned:
        await _send(worker, BrokenPipeError("start refused"))
    assert _status(worker.db) == "running" and wakes(worker.db) == []

    with pytest.raises(_CommittedTerminalFailure) as raised:
        await owned.value.commit_unverified()
    await turn_core.drive_turn_settlement(raised.value.settlement)

    told = wakes(worker.db)
    assert len(told) == 1 and "start refused" in told[0]["content"]
    assert worker.driven == ["parent"]


async def test_cancelled_start_tells_the_parent_nothing(worker):
    await _fail_start(worker, asyncio.CancelledError())

    assert _status(worker.db) == "cancelled"
    assert wakes(worker.db) == [] and worker.driven == []


async def test_parent_learns_its_message_did_not_run_while_the_worker_goes_on(worker, next_turn):
    _wait_behind(worker)

    await _fail_start(worker, ValueError("start refused"))

    next_turn.assert_awaited_once()
    told = wakes(worker.db)
    assert len(told) == 1 and worker.driven == ["parent"]
    assert "start refused" in told[0]["content"] and '"failed_message_ids": ["input"]' in told[0]["content"]
    assert "did not run" in told[0]["content"] and "has stopped" not in told[0]["content"]


async def test_parent_is_not_told_the_worker_stopped_when_it_goes_on(worker, next_turn):
    """The lost message was not the parent's, and the worker is already on its next one."""
    worker.db.execute("UPDATE messages SET metadata=? WHERE id='input'", (json.dumps({}),))
    worker.db.commit()
    _wait_behind(worker)

    await _fail_start(worker, ValueError("start refused"))

    next_turn.assert_awaited_once()
    assert wakes(worker.db) == [] and worker.driven == []


async def test_input_that_may_have_arrived_is_not_reported_as_a_failed_start(worker):
    """An unproven delivery ends the Turn elsewhere; this notice would say to send the work again."""
    from core import turn_core
    from subagents import cc_accept

    settlement = await cc_accept.finish_unverified_input_delivery(
        "worker", worker.live, worker.identity, AsyncMock(), bcast=MagicMock())
    await turn_core.drive_turn_settlement(settlement)

    assert _status(worker.db) == "error"
    assert wakes(worker.db) == [] and worker.driven == []
