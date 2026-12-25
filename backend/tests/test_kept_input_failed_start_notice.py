"""A failed start that keeps its message queued never says the worker stopped, and is told once."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.child_parent_notice_helpers import delegated, wakes
from vendor_account_fixtures import MODEL, accounts, claude, signed_in_default  # noqa: F401

pytestmark = pytest.mark.asyncio

FROM_PARENT = {"sender_kind": "agent", "from_thread": "parent"}


@pytest.fixture
def worker(claude, monkeypatch):  # noqa: F811
    """A parent waiting on a Claude Code worker on a real account, its message claimed and unwritten."""
    from connections.account_policy import select_account
    from infra.thread_driver import admit_input
    from plans import public
    from subagents import cc_accept

    db = claude.db
    for thread_id, spawned_by in (("parent", None), ("worker", "parent")):
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,spawned_by,model,created_at,updated_at) "
            "VALUES (?,'user','destination-project',?,?,'t','t')", (thread_id, spawned_by, MODEL))
    db.commit()
    delegated(db)
    signed_in_default("claude-code", db=db)
    select_account("worker", "claude-code", account_id=claude.first, db=db)
    db.commit()
    admitted = admit_input("worker", role="user", content="work", intent="apply_now", message_id="input",
                           turn_id="turn", boot_epoch="boot", admitted_at="t", metadata=FROM_PARENT, db=db)
    db.commit()
    assert admitted.batch is not None
    live = MagicMock()
    live.corsia_turn = admitted.batch.identity
    live.turn_terminal = live.resume_verdict = None
    live.event_lock = asyncio.Lock()
    live.checkpoint_wait_scope.stop_requested = False
    monkeypatch.setattr(public, "drive_threads", AsyncMock())
    monkeypatch.setattr(cc_accept, "consume_and_attach_terminal_context_usage", AsyncMock())
    return SimpleNamespace(db=db, live=live, batch=admitted.batch, identity=admitted.batch.identity,
                           account=claude.first)


async def _refuse_start(worker, error):
    """Refuse the start before anything is written, as the runtime does."""
    from core import turn_core
    from subagents import cc_accept
    from subagents.cc_process_exit import _CommittedTerminalFailure

    worker.live.session.feed = AsyncMock(side_effect=error)
    with pytest.raises(_CommittedTerminalFailure) as raised:
        await cc_accept._feed_frame(
            "worker", worker.live, SimpleNamespace(turn_text="work"), cc_accept._DeliveryObservation(None),
            settle_delivery=None, settle_delivery_terminal=None, identity=worker.identity,
            bcast=MagicMock(), media_projection=None)
    await turn_core.drive_turn_settlement(raised.value.settlement)


def _input_state(db) -> str:
    return db.execute("SELECT delivery_state FROM messages WHERE id='input'").fetchone()[0]


def _limited_checkpoint(worker, *, limited_target):
    from connections import harness_usage
    from core.checkpoint_types import CheckpointUnavailable
    from llm.context_window import resolve_window_for_row
    from llm.resolution import _target_row
    from vendor_account_fixtures import receipt_of

    harness_usage.record_limited(
        provider="claude-code", receipt=receipt_of("claude-code", worker.account, db=worker.db),
        reason="usage_limit", resets_at="2099-01-01T00:00:00+00:00", source="rate_limit_update", db=worker.db)
    worker.db.commit()
    window = resolve_window_for_row(_target_row(MODEL, db=worker.db), db=worker.db)
    return CheckpointUnavailable(
        "Held: account limit on claude-code", context_window=window or 262_144, installed_checkpoint_id=None,
        limited_target=limited_target, limited_connection="claude-code")


async def test_start_refused_by_a_signed_out_account_tells_the_parent_once(worker):
    from connections.account_policy import AccountAdmissionError
    from connections.vendor_accounts import get_account, set_account_state

    account = get_account(worker.account, db=worker.db)
    set_account_state(account["id"], "signed_out", expected_revision=account["revision"], db=worker.db)
    worker.db.commit()

    await _refuse_start(worker, AccountAdmissionError("account_signed_out"))

    assert _input_state(worker.db) == "queued"
    told = wakes(worker.db)
    assert len(told) == 1 and "it is signed out" in told[0]["content"]


async def _shared_settlement(worker, error):
    from infra.failed_child_admission import settle_failed_batch

    await settle_failed_batch(worker.batch, error)


@pytest.mark.parametrize("settle", [_refuse_start, _shared_settlement])
async def test_message_held_for_a_reason_nothing_lifts_is_told(worker, settle):
    """The message stays queued, but no account change releases this reason: the worker has stopped."""
    from connections.account_holds import ACCOUNT_HOLD_REASONS
    from connections.account_policy import AccountAdmissionError

    reason = "account_session_home_mismatch"
    assert reason not in ACCOUNT_HOLD_REASONS

    await settle(worker, AccountAdmissionError(reason))

    assert _input_state(worker.db) == "queued"
    told = wakes(worker.db)
    assert len(told) == 1 and "has stopped" in told[0]["content"] and reason in told[0]["content"]


async def test_start_waiting_for_a_limited_checkpoint_is_not_told_as_stopped(worker):
    await _refuse_start(worker, _limited_checkpoint(worker, limited_target=MODEL))

    assert _input_state(worker.db) == "queued"
    assert wakes(worker.db) == []


async def test_the_settlement_every_harness_shares_is_not_told_as_stopped_either(worker):
    await _shared_settlement(worker, _limited_checkpoint(worker, limited_target=MODEL))

    assert _input_state(worker.db) == "queued"
    assert wakes(worker.db) == []


async def test_start_whose_checkpoint_can_never_run_is_told(worker):
    """The same error type, but the message failed: nothing will run it again."""
    refused = _limited_checkpoint(worker, limited_target=None)
    await _refuse_start(worker, refused)

    assert _input_state(worker.db) == "failed"
    told = wakes(worker.db)
    assert len(told) == 1 and "has stopped" in told[0]["content"]
