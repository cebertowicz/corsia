"""A person's account pick lets a chat leave a limited account it already left once.

Rollover moves a chat off one limit reading once, so a replayed claim cannot cycle it. A pick
that puts the chat back on that account is a new binding: with rollover on and another account
ready, the chat moves on again instead of waiting for the reset. The claim, the planner, the
mover and the picker's writer are the real ones; only the published receipt is captured.
"""
from __future__ import annotations

import json

import pytest

from connections import account_moves, harness_usage
from connections.account_policy import chosen_account_id, select_account
from connections.account_selection import rebind_idle_account
from infra.thread_input_types import ClaimedBatch, HeldAdmission
from vendor_account_fixtures import (  # noqa: F401
    _accept, _ready, _row, _start, accounts, receipt_of, set_legacy_policy,
)

RESET = "2099-01-01T00:00:00+00:00"
OTHER_VENDOR = "claude-code/other"


@pytest.fixture
def left(accounts, monkeypatch):  # noqa: F811
    """A chat that rolled over from its limited first account to its second, and is idle again."""
    db, _default, first, second = accounts
    for account in (first, second):
        _ready(db, account)
    set_legacy_policy("destination-project", "codex", allowlist=[first["id"], second["id"]],
                      default_account_id=first["id"], switch_on_limit=True, db=db)
    select_account("destination", "codex", db=db)
    harness_usage.record_limited(provider="codex", receipt=receipt_of("codex", first["id"], db=db),
                                 reason="five_hour_limit", resets_at=RESET, source="discovery", db=db)
    harness_usage.record_allowed(provider="codex", receipt=receipt_of("codex", second["id"], db=db),
                                 source="discovery", db=db)
    db.commit()
    monkeypatch.setattr(account_moves, "_publish", lambda receipt: None)
    _run(db, "earlier")
    assert _bound(db) == second["id"] and _reasons(db) == ["account_limit"]
    return db, first["id"], second["id"]


def _run(db, name):
    """Claim one input and settle its turn."""
    _accept(db, name)
    assert isinstance(_start(db, f"{name}-turn"), ClaimedBatch)
    db.execute("UPDATE active_turns SET status='completed' WHERE id=?", (f"{name}-turn",))
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE id=?", (name,))
    db.commit()


def _bound(db):
    return chosen_account_id("destination", "codex", db=db)


def _reasons(db):
    return [json.loads(row["metadata"])["reason"] for row in db.execute(
        "SELECT metadata FROM messages WHERE thread_id='destination'"
        " AND json_extract(metadata,'$.type')='account_switch' ORDER BY seq")]


def _pick(db, account_id):
    result = rebind_idle_account("destination", account_id, user_id="user", db=db)
    db.commit()
    return result


def test_a_chat_put_back_on_the_limited_account_moves_on_again(left):
    db, first, second = left
    assert _pick(db, first)["changed"] is True

    _run(db, "next")

    assert _bound(db) == second
    assert _reasons(db) == ["account_limit", "account_pinned", "account_limit"]


def test_a_pick_made_while_the_chat_runs_another_vendor_moves_on_at_its_next_claim(left):
    """The pick waits for the chat's return to that vendor; the same claim applies it and moves on."""
    db, first, second = left
    model = db.execute("SELECT model FROM threads WHERE id='destination'").fetchone()["model"]
    db.execute("INSERT INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,created_at,updated_at) "
               "VALUES (?,'Other',?,'claude-code','other','claude-code','t','t')", (OTHER_VENDOR, OTHER_VENDOR))
    db.execute("UPDATE threads SET model=? WHERE id='destination'", (OTHER_VENDOR,))
    db.commit()
    assert _pick(db, first)["pending"] is True
    db.execute("UPDATE threads SET model=? WHERE id='destination'", (model,))
    db.commit()

    _run(db, "next")

    assert _bound(db) == second
    assert _reasons(db) == ["account_limit", "account_pinned", "account_limit"]


def test_each_pick_allows_one_move(left):
    """Without a newer pick the same reading still cannot move the chat twice; a newer pick can."""
    db, first, second = left
    _pick(db, first)
    _run(db, "next")
    # Defensive stale-binding injection: the chat is back on the account with no pick behind it.
    db.execute("UPDATE thread_vendor_accounts SET account_id=? WHERE thread_id='destination' AND provider='codex'",
               (first,))
    db.commit()
    _accept(db, "held")
    assert isinstance(_start(db, "held-turn"), HeldAdmission)
    assert _row(db, "held")["delivery_state"] == "queued" and _bound(db) == first
    assert _reasons(db) == ["account_limit", "account_pinned", "account_limit"]

    _pick(db, second)
    _pick(db, first)
    assert isinstance(_start(db, "held-turn"), ClaimedBatch)
    assert _bound(db) == second


def test_a_pick_of_another_account_does_not_reopen_the_limited_one(left):
    db, first, second = left
    _pick(db, first)
    _run(db, "next")
    _pick(db, first)
    _pick(db, second)
    _run(db, "after")

    assert _bound(db) == second
    assert _reasons(db) == ["account_limit", "account_pinned", "account_limit", "account_pinned", "account_pinned"]
