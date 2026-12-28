"""What a worker's parent hears when the worker's login ends (#3566).

The claim that finds the head held for its account is the one that moves it, so the parent is told
only if that claim leaves the head held. The Turn end, the rollover and the notice are the real ones.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from automation import plan_liveness_terminal
from automation.turn_end_effects import PendingTurnEndEffects
from connections.account_lifecycle import sign_out_expired
from connections.account_receipts import capture_receipt
from connections.vendor_accounts import get_account
from infra.input_admission import accept_thread_input
from infra.thread_driver import finish_turn
from infra.thread_inputs import start_idle_turn
from plans import mutations, service
from test_ended_login_continue import _end, _settle, _turns, chat  # noqa: F401
from tests.child_parent_notice_helpers import db, delegated, wakes  # noqa: F401
from tests.test_child_parent_notice_rollover import _rollover_accounts
from vendor_account_fixtures import accounts, notification_owner, vendors  # noqa: F401

ENDED = "Failed to authenticate: this login reached its time limit and cannot be renewed."


def _now(seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _working(db):  # noqa: F811
    """A delegated worker running ``t1`` on the first of two signed-in accounts, with rollover on."""
    delegated(db)
    first, second = _rollover_accounts(db)
    accept_thread_input("worker", role="user", content="Go", intent="apply_now", message_id="brief", db=db)
    start_idle_turn("worker", turn_id="t1", boot_epoch="test", started_at=_now(), db=db)
    return first["id"], second["id"]


def _wait_behind(db, message_id):  # noqa: F811
    accept_thread_input("worker", role="user", content="And this", intent="queue_after_turn",
                        message_id=message_id, db=db)


def _sign_out(db, account_id):  # noqa: F811
    sign_out_expired(capture_receipt("codex", account_id=account_id, db=db), db=db)
    assert get_account(account_id, db=db)["state"] == "signed_out"


def _end_worker_turn(db):  # noqa: F811
    finish_turn("t1", outcome="error", error=ENDED, ended_at=_now(5), successor_turn_id="t2",
                boot_epoch="test", db=db)
    plan_liveness_terminal.on_thread_turn_complete(
        "worker", outcome="error", error=ENDED, turn_id="t1", db=db, effects=PendingTurnEndEffects())


def _told(db):  # noqa: F811
    """Each kind of wake the parent was given, in order and once."""
    return list(dict.fromkeys(str(row["id"]).split(":")[1] for row in wakes(db)))


@pytest.mark.parametrize("waiting", [False, True], ids=("only-the-continue", "a-message-waiting"))
def test_a_worker_that_moves_on_tells_its_parent_nothing(db, waiting):  # noqa: F811
    first, second = _working(db)
    if waiting:
        _wait_behind(db, "next")
    _sign_out(db, first)

    _end_worker_turn(db)

    assert _turns(db, "worker") == [("error", first), ("running", second)]
    assert _told(db) == []


def test_a_stale_wake_dropped_ahead_of_the_head_tells_nothing_either(db, monkeypatch):  # noqa: F811
    from automation.continuation import validity

    first, second = _working(db)
    _wait_behind(db, "stale")
    db.execute("UPDATE messages SET continuation_condition='{\"kind\": \"plan\"}' WHERE id='stale'")
    db.commit()
    _wait_behind(db, "next")
    monkeypatch.setattr(validity, "is_claimable", lambda *_args, **_kwargs: False)
    _sign_out(db, first)

    _end_worker_turn(db)

    assert db.execute("SELECT delivery_error FROM messages WHERE id='stale'").fetchone()[0] == "stale_plan_wake"
    assert _turns(db, "worker") == [("error", first), ("running", second)]
    assert _told(db) == []


def test_the_parent_is_told_when_no_other_account_is_left(db):  # noqa: F811
    first, second = _working(db)
    _wait_behind(db, "next")
    _sign_out(db, first)
    _sign_out(db, second)

    _end_worker_turn(db)

    assert _turns(db, "worker") == [("error", first)]
    assert _told(db) == ["child_provider_refused"]


def test_the_parent_is_told_when_the_claim_does_not_move_the_work(db, monkeypatch):  # noqa: F811
    """Another account being ready is not enough: what counts is whether the claim took it."""
    from connections import account_rollover

    first, _second = _working(db)
    _wait_behind(db, "next")
    monkeypatch.setattr(account_rollover, "plan_rollover", lambda *_args, **_kwargs: None)
    _sign_out(db, first)

    _end_worker_turn(db)

    assert _turns(db, "worker") == [("error", first)]
    assert _told(db) == ["child_provider_refused"]


@pytest.mark.real_harness_cli
async def test_a_sign_out_found_later_adds_no_second_notice(chat):  # noqa: F811
    """The parent has already heard that the Turn failed; the worker going on tells it nothing false."""
    db, worker, first, second = chat()  # noqa: F811
    db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
               "SELECT 'parent',user_id,model,project_id,'t','t' FROM threads WHERE id=?", (worker,))
    db.execute("UPDATE threads SET spawned_by='parent' WHERE id=?", (worker,))
    db.commit()
    step = service.add_node(service.ensure_plan("thread", "parent", db=db).id, kind="task", title="Delegate",
                            acceptance_criteria="Reviewed", spawn_kind="claude-code", db=db)
    service.transition_node(step.id, "active", db=db)
    service.add_node(service.ensure_plan("thread", worker, db=db).id, kind="task", title="Work",
                     acceptance_criteria="Done", db=db)
    mutations.attach_spawned_thread(step.id, worker, db=db)

    _end(db)
    plan_liveness_terminal.on_thread_turn_complete(
        worker, outcome="error", error=ENDED, turn_id="t1", db=db, effects=PendingTurnEndEffects())
    assert _told(db) == ["child_turn_errored"]
    await _settle()

    assert _turns(db, worker) == [("error", first), ("running", second)]
    assert _told(db) == ["child_turn_errored"]
