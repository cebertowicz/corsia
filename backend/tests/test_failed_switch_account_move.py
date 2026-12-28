"""A chat whose model switch failed still moves off an account at its limit.

A failed switch keeps its columns for display, but its destination never writes
again. Only a switch that can still commit holds the chat on its account.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from connections import account_moves, harness_usage, harness_usage_check
from connections.account_evidence import mark_discovery
from connections.account_policy import select_account
from connections.account_receipts import capture_receipt
from connections.account_selection import rebind_idle_account
from connections.vendor_accounts import default_account
from infra.database import write_transaction
from infra.model_switches import activate_ready_switch, fail_switch, request_switch
from infra.thread_driver import admit_input
from infra.thread_input_types import ClaimedBatch
from infra.thread_inputs import start_idle_turn
from thread.model_runtime import post_account_switch_effects
from vendor_account_fixtures import accounts, receipt_of, set_legacy_policy, vendors  # noqa: F401

CHAT, SOURCE, DESTINATION = "switched", "claude-code/claude-fable-5-2", "claude-code/claude-opus-5-6"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def chat(accounts, vendors, monkeypatch):  # noqa: F811
    """A chat on the first account whose switch to DESTINATION failed; returns (db, first, second)."""
    db, extra = vendors
    first, second = default_account("claude-code"), extra["claude-code"]
    db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
               "VALUES (?,'user',?,'destination-project','t','t')", (CHAT, SOURCE))
    for model in (SOURCE, DESTINATION):
        db.execute("INSERT INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,"
                   "context_window,created_at,updated_at) VALUES (?,'T',?,'claude-code',?,'claude-code',200000,'t','t')",
                   (model, model, model.split("/")[1]))
    db.commit()
    for account in (first, second):
        mark_discovery(account["id"], receipt=capture_receipt("claude-code", account_id=account["id"], db=db),
                       status="ready", db=db,
                       models={m: {"available": True, "resolved_identity": "s"} for m in (SOURCE, DESTINATION)})
    set_legacy_policy("destination-project", "claude-code", allowlist=[first["id"], second["id"]],
                      default_account_id=first["id"], switch_on_limit=True, db=db)
    select_account(CHAT, "claude-code", account_id=first["id"], db=db)
    db.commit()
    monkeypatch.setattr(account_moves, "_publish", lambda _event: None)
    monkeypatch.setattr(harness_usage_check, "schedule_account_check", lambda *_a, **_k: None)
    request_switch(CHAT, DESTINATION, operation_id="op1", requested_at="t", user_id="user", db=db)
    fail_switch("op1", error="destination refused", db=db)
    return db, first["id"], second["id"]


def _usage(db, account_id, state, *, minutes_ago):
    verdict = {"state": state, "source": "discovery", "scope_model": None,
               "observed_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()}
    if state == "limited":
        verdict |= {"reason": "five_hour_limit", "resets_at": (NOW + timedelta(hours=3)).isoformat()}
    harness_usage.record_usage(provider="claude-code", verdict=verdict,
                               receipt=receipt_of("claude-code", account_id, db=db), db=db)


def _send(db, name):
    return admit_input(CHAT, role="user", content=name, intent="apply_now", message_id=name,
                       turn_id=f"turn-{name}", boot_epoch="test", admitted_at="t", db=db).batch


def _ran_on(db, batch):
    """The account a claimed turn runs on, or None when the message still waits."""
    if not isinstance(batch, ClaimedBatch):
        return None
    return db.execute("SELECT vendor_account_id FROM active_turns WHERE id=?", (batch.turn_id,)).fetchone()[0]


def _bound(db, provider):
    return db.execute("SELECT account_id FROM thread_vendor_accounts WHERE thread_id=? AND provider=?",
                      (CHAT, provider)).fetchone()[0]


@pytest.mark.parametrize(("status", "moves"), [
    ("failed", True), ("preparing", False), ("ready", False), (None, False),
])
def test_only_a_switch_that_can_still_commit_keeps_the_chat_on_a_limited_account(chat, status, moves):
    db, first, second = chat
    _usage(db, first, "limited", minutes_ago=5)
    _usage(db, second, "limited", minutes_ago=5)
    assert _ran_on(db, _send(db, "waits")) is None

    db.execute("UPDATE threads SET switch_status=? WHERE id=?", (status, CHAT))
    db.commit()
    _usage(db, second, "allowed", minutes_ago=1)

    assert account_moves.movable_thread(CHAT, db=db) is moves
    batch = start_idle_turn(CHAT, turn_id="next", boot_epoch="test", started_at="t", db=db)
    assert _ran_on(db, batch) == (second if moves else None)


def test_a_move_after_a_failed_switch_keeps_the_failure_shown_and_lets_it_be_retried(chat):
    db, first, second = chat
    _usage(db, first, "limited", minutes_ago=5)
    _usage(db, second, "allowed", minutes_ago=5)
    assert _ran_on(db, _send(db, "moves")) == second
    row = db.execute("SELECT model,pending_model,switch_status,switch_error FROM threads WHERE id=?", (CHAT,)).fetchone()
    assert tuple(row) == (SOURCE, DESTINATION, "failed", "destination refused")

    db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id=?", (CHAT,))
    db.execute("DELETE FROM active_turns WHERE thread_id=?", (CHAT,))
    db.commit()
    request_switch(CHAT, DESTINATION, operation_id="op2", requested_at="t2", user_id="user", db=db)
    db.execute("UPDATE threads SET switch_status='ready' WHERE id=?", (CHAT,))
    db.commit()
    with write_transaction(db, scope="commit_retry") as connection:
        activate_ready_switch(connection, CHAT, committed_at="t3")

    assert _ran_on(db, _send(db, "after")) == second
    row = db.execute("SELECT model,switch_operation_id FROM threads WHERE id=?", (CHAT,)).fetchone()
    assert tuple(row) == (DESTINATION, None)


@pytest.mark.parametrize(("case", "shown"), [
    ("failure still stands", (DESTINATION, "failed", "destination refused", "op1")),
    ("retried since the move", (DESTINATION, "preparing", None, "op2")),
    ("switched since the move", (None, None, None, None)),
])
def test_the_frame_an_open_chat_gets_after_a_move_reports_the_stored_switch(chat, monkeypatch, case, shown):
    db, _first, second = chat
    moved, frames = [], []
    monkeypatch.setattr(account_moves, "_publish", moved.append)
    monkeypatch.setattr("infra.state.broadcast_event", lambda _thread, _user, frame: frames.append(frame))
    rebind_idle_account(CHAT, second, user_id="user", db=db)
    if case == "retried since the move":
        request_switch(CHAT, DESTINATION, operation_id="op2", requested_at="t2", user_id="user", db=db)
    elif case == "switched since the move":
        db.execute("UPDATE threads SET pending_model=NULL,switch_status=NULL,switch_error=NULL,"
                   "switch_operation_id=NULL WHERE id=?", (CHAT,))
    db.commit()

    asyncio.run(post_account_switch_effects(moved[0]))
    frame = next(item for item in frames if item["type"] == "thread_updated")
    assert frame["account_id"] == second
    assert (frame["pending_model"], frame["switch_status"], frame["switch_error"],
            frame["switch_operation_id"]) == shown


@pytest.mark.parametrize(("status", "applies_now"), [("failed", True), ("preparing", False), ("ready", False)])
def test_an_account_the_person_picks_after_a_failed_switch_applies_at_once(chat, status, applies_now):
    db, first, second = chat
    db.execute("UPDATE threads SET switch_status=? WHERE id=?", (status, CHAT))
    db.commit()
    chosen = rebind_idle_account(CHAT, second, user_id="user", db=db)
    assert (chosen["changed"], bool(chosen.get("pending"))) == (applies_now, not applies_now)
    assert _bound(db, "claude-code") == (second if applies_now else first)


def test_a_failed_switch_to_the_other_vendor_moves_only_the_running_vendor(chat, accounts):  # noqa: F811
    db, first, second = chat
    codex = default_account("codex")["id"]
    select_account(CHAT, "codex", account_id=codex, db=db)
    db.execute("UPDATE threads SET pending_model='codex/gpt-6.1-terra' WHERE id=?", (CHAT,))
    db.commit()
    _usage(db, first, "limited", minutes_ago=5)
    _usage(db, second, "allowed", minutes_ago=5)
    assert _ran_on(db, _send(db, "moves")) == second
    assert (_bound(db, "claude-code"), _bound(db, "codex")) == (second, codex)
