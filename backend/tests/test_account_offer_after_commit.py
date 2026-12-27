"""An account save looks for heads it could now take over only after it has committed.

Pins, for each of the four saves that offer heads: the same held head is scheduled,
the look-up reads with no write transaction open, and a look-up that raises leaves
the save committed.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from connections import harness_usage
from connections.account_evidence import check_verdict, mark_check
from connections.vendor_accounts import get_account
from infra.database import write_transaction
from test_account_second_usable import _discover, _hold, _vendor
from vendor_account_fixtures import accounts  # noqa: F401

PROVIDER = "codex"


def _usage_reading(db, v, receipt, monkeypatch):
    harness_usage.record_allowed(provider=PROVIDER, source="rate_limit_update", receipt=receipt, db=db)


def _login_check(db, v, receipt, monkeypatch):
    from connections.harness_usage_check import _commit_check

    _commit_check(PROVIDER, receipt, True)


def _discovery_bundle(db, v, receipt, monkeypatch):
    from connections.account_discovery_commit import commit_discovery_bundle

    commit_discovery_bundle(
        PROVIDER, SimpleNamespace(usage_report=None, cache_stage=None), [{"selector_id": "test", "available": True}],
        context=SimpleNamespace(receipt=receipt, account_id=v.second["id"]), harness_version="test", db=db)


def _completed_turn(db, v, receipt, monkeypatch):
    from subagents.turn_account_error import settle_turn_login

    assert mark_check(v.second["id"], receipt, ok=False, db=db)
    db.commit()
    monkeypatch.setattr("infra.vendor_login.read_turn_receipt", lambda _turn_id, *, db: receipt)
    with write_transaction(db, scope="finish_turn") as connection:
        settle_turn_login("turn", "completed", db=connection)


def _other_connection(db):
    other = sqlite3.connect(db.execute("PRAGMA database_list").fetchone()["file"], timeout=0)
    other.row_factory = sqlite3.Row
    return other


def _write_lock_free(db):
    other = _other_connection(db)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        other.close()


def _committed(db, v):
    """The second account's stored facts as another connection reads them."""
    path = db.execute("PRAGMA database_list").fetchone()["file"]
    other = sqlite3.connect(path)
    other.row_factory = sqlite3.Row
    try:
        usage = harness_usage.stored_usage(provider=PROVIDER, account_id=v.second["id"], db=other)
        return usage, check_verdict(get_account(v.second["id"], db=other))
    finally:
        other.close()


SAVES = {
    "usage_reading": (_usage_reading, lambda usage, check: "allowed" in str(usage)),
    "login_check": (_login_check, lambda usage, check: check is True),
    "discovery_bundle": (_discovery_bundle, None),
    "completed_turn": (_completed_turn, lambda usage, check: check is True),
}


def _held(db, monkeypatch):
    v = _vendor(db, PROVIDER)
    _discover(db, PROVIDER, v.first, v.model)
    receipt = _discover(db, PROVIDER, v.second, v.model)
    _hold(db, monkeypatch, v)
    return v, receipt


@pytest.mark.parametrize("save", SAVES)
def test_the_look_up_runs_with_no_save_open_and_schedules_the_held_head(accounts, monkeypatch, save):  # noqa: F811
    import infra.connection_limit_drive as drive
    import infra.connection_limit_release as release
    from infra.database import get_db

    db = accounts[0]
    v, receipt = _held(db, monkeypatch)
    offers, open_saves = [], []
    original = release.limited_project_threads

    def limited(project_id, provider, *, db):
        # The look-up holds a read snapshot; another writer can still take the write lock.
        open_saves.append(_write_lock_free(accounts[0]))
        return original(project_id, provider, db=db)

    monkeypatch.setattr(release, "limited_project_threads", limited)
    monkeypatch.setattr(drive, "schedule_limited_heads", offers.append)

    SAVES[save][0](db, v, receipt, monkeypatch)

    assert offers == [[v.thread]]
    assert open_saves and all(open_saves)
    assert not get_db().in_transaction


@pytest.mark.parametrize("save", SAVES)
def test_a_look_up_that_raises_leaves_the_save_committed(accounts, monkeypatch, caplog, save):  # noqa: F811
    import infra.connection_limit_drive as drive
    import infra.connection_limit_release as release

    db = accounts[0]
    v, receipt = _held(db, monkeypatch)
    offers = []

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic look-up failure")

    monkeypatch.setattr(release, "limited_project_threads", broken)
    monkeypatch.setattr(drive, "schedule_limited_heads", offers.append)
    before = db.execute("SELECT * FROM vendor_accounts WHERE id=?", (v.second["id"],)).fetchone()

    SAVES[save][0](db, v, receipt, monkeypatch)

    assert offers == [] and "after-commit effect failed" in caplog.text
    assert not db.in_transaction
    check = SAVES[save][1]
    if check is not None:
        assert check(*_committed(db, v))
    else:
        after = db.execute("SELECT * FROM vendor_accounts WHERE id=?", (v.second["id"],)).fetchone()
        assert tuple(after) != tuple(before)


def test_a_chat_deleted_during_the_look_up_does_not_cost_the_others_their_offer(accounts, monkeypatch, caplog):  # noqa: F811
    import infra.connection_limit_drive as drive
    import infra.held_admission as held_admission
    from connections.account_policy import select_account
    from infra.input_admission import accept_thread_input
    from infra.thread_inputs import start_idle_turn

    db = accounts[0]
    v, receipt = _held(db, monkeypatch)
    second = "second-held"
    db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
               "VALUES (?,'user',?,'destination-project','t','t')", (second, v.model))
    db.commit()
    select_account(second, v.provider, account_id=v.first["id"], db=db)
    accept_thread_input(second, role="user", content="input", intent="apply_now", message_id="second-input", db=db)
    assert type(start_idle_turn(second, turn_id="second-turn", boot_epoch="test", started_at="t", db=db)
                ).__name__ == "HeldAdmission"
    offers, deleted = [], []
    original = held_admission.limited_admission

    def read_after_delete(thread_id, model, **kwargs):
        # Both chats are listed by now; delete the one not being read, before its own read.
        if not deleted:
            gone = second if thread_id == v.thread else v.thread
            other = _other_connection(db)
            try:
                other.execute("DELETE FROM messages WHERE thread_id=?", (gone,))
                other.execute("DELETE FROM threads WHERE id=?", (gone,))
                other.commit()
            finally:
                other.close()
            deleted.append(gone)
        return original(thread_id, model, **kwargs)

    monkeypatch.setattr(held_admission, "limited_admission", read_after_delete)
    monkeypatch.setattr(drive, "schedule_limited_heads", offers.append)

    _usage_reading(db, v, receipt, monkeypatch)

    assert deleted
    assert db.execute("SELECT 1 FROM threads WHERE id=?", (deleted[0],)).fetchone() is None
    assert [record.getMessage() for record in caplog.records if record.levelname == "ERROR"] == []
    assert [sorted(offer) for offer in offers] == [sorted([v.thread, second])]
