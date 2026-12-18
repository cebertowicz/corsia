"""A thread bound to a signed-out account takes the project's existing rollover (#3566).

A failed login check already moves a thread's queued input to a ready account of the same
provider when the project has rollover on. The check then signs that login out once the vendor
says so (and a Turn that ends on the expired-login error signs it out too), so a signed-out
bound account is the same case and takes the same move. The claim, the rollover planner, the
mover and the sign-out owner are the real ones; only the published receipt is captured.
"""
from __future__ import annotations

import pytest

from connections import account_moves, account_rollover, harness_usage
from connections.account_holds import model_account_hold
from connections.account_lifecycle import sign_out_expired
from connections.account_policy import chosen_account_id, select_account
from connections.vendor_accounts import get_account
from vendor_account_fixtures import (  # noqa: F401
    _accept, _ready, _row, _start, accounts, receipt_of, set_legacy_policy,
)

pytestmark = pytest.mark.real_harness_cli

SIGNED_OUT = "account_signed_out"
RESET = "2099-01-01T00:00:00+00:00"


def _signed_out_pair(fixture, monkeypatch, *, rollover=True):
    """A codex scope whose bound first account was signed out and whose second is ready and allowed."""
    db, _default, first, second = fixture
    for account in (first, second):
        _ready(db, account)
    set_legacy_policy("destination-project", "codex", allowlist=[first["id"], second["id"]],
                      default_account_id=first["id"], switch_on_limit=rollover, db=db)
    select_account("destination", "codex", db=db)
    harness_usage.record_allowed(provider="codex", receipt=receipt_of("codex", second["id"], db=db),
                                 source="discovery", db=db)
    db.commit()
    sign_out_expired(receipt_of("codex", first["id"], db=db), db=db)
    db.commit()
    assert get_account(first["id"], db=db)["state"] == "signed_out"
    published = []
    monkeypatch.setattr(account_moves, "_publish", published.append)
    return db, first, second, published


def _switch_rows(db):
    return db.execute("SELECT content,metadata FROM messages WHERE thread_id='destination'"
                      " AND metadata LIKE '%account_switch%'").fetchall()


def test_a_thread_on_a_signed_out_account_moves_when_rollover_is_on(accounts, monkeypatch):
    """Rollover on: the queued input moves to the ready account and runs there, with the existing row."""
    db, _first, second, published = _signed_out_pair(accounts, monkeypatch)
    _accept(db, "m")

    batch = _start(db, "first")  # the real claim plans and commits the move, then claims the Turn

    assert batch is not None
    assert chosen_account_id("destination", "codex", db=db) == second["id"]
    assert db.execute("SELECT vendor_account_id FROM active_turns WHERE id=?",
                      (batch.turn_id,)).fetchone()[0] == second["id"]
    rows = _switch_rows(db)
    assert len(rows) == 1 and rows[0]["content"].startswith("Moved to ")
    assert SIGNED_OUT in rows[0]["metadata"]
    assert published and published[-1]["account_id"] == second["id"]
    assert model_account_hold("destination", "codex/test", db=db) is None


def test_a_signed_out_thread_holds_as_before_when_rollover_is_off(accounts, monkeypatch):
    """Rollover off: the input stays queued on its account with the existing signed-out hold."""
    db, first, _second, published = _signed_out_pair(accounts, monkeypatch, rollover=False)
    _accept(db, "m")

    assert _start(db, "first") is None
    held = _row(db, "m")
    assert (held["delivery_state"], held["write_outcome"], held["delivery_error"]) == (
        "queued", "proved_no_write", SIGNED_OUT)
    assert chosen_account_id("destination", "codex", db=db) == first["id"]
    assert _switch_rows(db) == [] and published == []


def test_a_signed_out_thread_holds_when_no_other_account_is_ready(accounts, monkeypatch):
    """No usable destination: nothing moves, and the input keeps its signed-out hold."""
    db, first, second, published = _signed_out_pair(accounts, monkeypatch)
    harness_usage.record_limited(provider="codex", receipt=receipt_of("codex", second["id"], db=db),
                                 reason="five_hour_limit", resets_at=RESET, source="discovery", db=db)
    db.commit()
    _accept(db, "m")

    assert _start(db, "first") is None
    assert _row(db, "m")["delivery_error"] == SIGNED_OUT
    assert chosen_account_id("destination", "codex", db=db) == first["id"]
    assert _switch_rows(db) == [] and published == []


def test_the_same_sign_out_plans_its_move_once(accounts, monkeypatch):
    """The sign-out's lifecycle revision anchors the move: one plan id per sign-out, committed once."""
    from infra.database import write_transaction
    from infra.thread_inputs import _claimable_prefix

    db, _first, _second, _published = _signed_out_pair(accounts, monkeypatch)
    _accept(db, "m")

    def planned():
        # The claim reads its prefix inside its writer transaction; a read-only plan commits nothing.
        with write_transaction(db, scope="test_signed_out_plan") as connection:
            prefix = _claimable_prefix(connection, "destination", movable=True)
            assert prefix is not None
            return account_rollover.plan_rollover("destination", eligible_rows=prefix[2], db=connection)

    plan = planned()
    assert plan is not None and plan["reason"] == SIGNED_OUT
    assert planned()["message_id"] == plan["message_id"]
    assert _start(db, "first") is not None
    rows = db.execute("SELECT id FROM messages WHERE thread_id='destination'"
                      " AND metadata LIKE '%account_switch%'").fetchall()
    assert [row["id"] for row in rows] == [plan["message_id"]]


def test_a_hold_on_an_account_still_signed_in_is_not_taken_as_signed_out(accounts, monkeypatch):
    """Only the bound account's own signed-out state opens the move, not the reason string alone."""
    db, _default, first, second = accounts
    for account in (first, second):
        _ready(db, account)
    set_legacy_policy("destination-project", "codex", allowlist=[first["id"], second["id"]],
                      default_account_id=first["id"], switch_on_limit=True, db=db)
    select_account("destination", "codex", db=db)
    db.commit()
    assert account_rollover.movable_hold("destination", "codex/test", SIGNED_OUT, db=db) is False
