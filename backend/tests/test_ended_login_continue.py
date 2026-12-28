"""A Turn whose login ended continues once on another ready account, with no new input (#3566).

The Turn's end asks for one login check; the vendor's "not signed in" signs the account out after the
Turn has settled, so nothing is left to claim the move. The Turn end, the check, the sign-out, the
rollover and the claim are the real ones; only the vendor's replies and the provider call are faked.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from connections import account_controls, claude_discovery, harness_usage
from connections import harness_usage_check as checks
from connections.account_lifecycle import sign_out_expired
from connections.vendor_accounts import get_account
from infra.ended_login_continue import login_ended_message_id
from infra.focus_rows import NEVER_DRAWN_EVENT_TYPES
from infra.input_admission import accept_thread_input
from infra.thread_driver import finish_turn
from infra.thread_input_types import ClaimedBatch
from test_limit_refusal_continue import _running_turn, _setup
from test_provider_sources import _err, _stream
from vendor_account_fixtures import accounts, notification_owner, receipt_of, vendors  # noqa: F401

pytestmark = pytest.mark.real_harness_cli

#: Claude Code's text on Dec 23, 2026; no list of error texts knows it.
ENDED = "Failed to authenticate: this login reached its time limit and cannot be renewed."
RESET = "2099-01-01T00:00:00+00:00"


@pytest.fixture
def chat(accounts, vendors, monkeypatch, notification_owner):  # noqa: F811
    """A chat working on its first account, a ready second one, and a vendor that says 'signed out'."""
    def build(*, rollover=True, signed_in=False):
        async def control(_binary, _frames, **_kwargs):
            return _stream(_err("corsia-usage", "usage unavailable"))

        async def binary(_provider):
            return "/synthetic/claude"

        async def status(_provider, _home, _binary):
            return signed_in, {}, None

        monkeypatch.setattr(claude_discovery, "run_claude_control", control)
        monkeypatch.setattr(checks, "_binary_for", binary)
        monkeypatch.setattr(account_controls, "_binary", binary)
        monkeypatch.setattr(account_controls, "_vendor_status", status)
        for name, empty in (("_CHECKS", {}), ("_LAST_STARTED", {}), ("_NEW_LOGIN_PENDING", set())):
            monkeypatch.setattr(checks, name, empty)
        db, thread, first, second, _events = _setup(accounts, vendors, monkeypatch, "claude-code", rollover=rollover)
        _running_turn(db, thread)
        return db, thread, first["id"], second["id"]
    return build


async def _settle():
    """Let the check, the sign-in verify and any chat they start finish on this loop."""
    from infra.background_tasks import background_tasks

    loop = asyncio.get_running_loop()
    for _ in range(20):
        await asyncio.sleep(0.02)
        if pending := [task for task in list(background_tasks) if task.get_loop() is loop and not task.done()]:
            await asyncio.gather(*pending, return_exceptions=True)


def _end(db, turn="t1", outcome="error", error=ENDED):
    return finish_turn(turn, outcome=outcome, error=error, ended_at="t2", successor_turn_id=f"next-{turn}",
                       boot_epoch="test", db=db)


def _continues(db, thread):
    return db.execute("SELECT id,metadata FROM messages WHERE thread_id=? AND id LIKE '%-continue:%'",
                      (thread,)).fetchall()


def _turns(db, thread):
    return [tuple(row) for row in db.execute(
        "SELECT status,vendor_account_id FROM active_turns WHERE thread_id=? ORDER BY turn_order", (thread,))]


async def test_a_turn_whose_login_ended_goes_on_by_itself_on_the_next_account(chat, notification_owner):  # noqa: F811
    db, thread, first, second = chat()

    assert not isinstance(_end(db).successor, ClaimedBatch)  # the sign-out isn't known yet
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    (row,) = _continues(db, thread)
    metadata = json.loads(row["metadata"])
    assert (row["id"], metadata["stopped_turn_id"]) == (login_ended_message_id("t1"), "t1")
    assert metadata["event_type"] in NEVER_DRAWN_EVENT_TYPES  # no new line in the chat
    assert _turns(db, thread) == [("error", first), ("running", second)]
    assert [batch.thread_id for batch in notification_owner] == [thread]


async def test_a_login_signed_out_before_its_turn_settles_goes_on_too(chat):
    """The exact expired-login text signs the login out first; the Turn's own successor continues."""
    db, thread, first, second = chat()
    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    terminal = _end(db)

    assert isinstance(terminal.successor, ClaimedBatch)
    assert [item.message_id for item in terminal.successor.items] == [login_ended_message_id("t1")]
    await _settle()
    assert len(_continues(db, thread)) == 1
    assert _turns(db, thread) == [("error", first), ("running", second)]


async def test_every_chat_that_asked_the_same_check_goes_on(chat, accounts, vendors):  # noqa: F811
    from connections.account_policy import select_account

    db, thread, first, second = chat()
    db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
               "VALUES ('other','user','claude-code/test','destination-project','t','t')")
    db.commit()
    select_account("other", "claude-code", account_id=first, db=db)
    _running_turn(db, "other", turn="t-other", message="m-other")

    _end(db)
    _end(db, "t-other")
    await _settle()

    for name in (thread, "other"):
        assert _turns(db, name) == [("error", first), ("running", second)]


async def test_a_login_found_ended_by_a_manual_check_goes_on_too(chat, monkeypatch):
    """Verify gets the same signed-out answer as the usage check, so its sign-out continues the chat too."""
    db, thread, first, second = chat(signed_in=True)
    _end(db)
    await _settle()

    async def signed_out(_provider, _home, _binary):
        return False, {}, None

    monkeypatch.setattr(account_controls, "_vendor_status", signed_out)
    assert (await account_controls.verify(first))["state"] == "signed_out"
    await _settle()

    assert _turns(db, thread) == [("error", first), ("running", second)]


async def test_a_manual_check_still_signs_out_an_account_with_no_login_receipt(chat):
    from connections.account_evidence import discovery_record, store_record

    db, _thread, first, _second = chat()
    store_record(first, discovery_record(get_account(first, db=db)) | {"auth_state": "unknown"}, db=db)
    db.commit()
    assert receipt_of("claude-code", first, db=db) is None

    assert (await account_controls.verify(first))["state"] == "signed_out"
    await _settle()


@pytest.mark.parametrize("signed_out_first", [False, True])
async def test_a_chat_being_deleted_is_skipped_and_the_others_go_on(chat, accounts, vendors, signed_out_first):  # noqa: F811
    from connections.account_policy import select_account
    from infra.admission_fence import fence

    db, thread, first, second = chat()
    db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
               "VALUES ('other','user','claude-code/test','destination-project','t','t')")
    db.commit()
    select_account("other", "claude-code", account_id=first, db=db)
    _running_turn(db, "other", turn="t-other", message="m-other")
    if signed_out_first:
        sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    with fence() as deleting:
        deleting.add([thread])
        _end(db)
        _end(db, "t-other")
        await _settle()

    assert _continues(db, thread) == [] and _turns(db, thread) == [("error", first)]
    assert _turns(db, "other") == [("error", first), ("running", second)]


async def test_a_chat_that_failed_earlier_is_not_revived(chat):
    """A Turn that failed before the login last answered failed for another reason."""
    db, thread, first, _second = chat()
    db.execute("UPDATE active_turns SET status='error',error='an old failure',"
               "ended_at='2020-01-01T00:00:00+00:00' WHERE id='t1'")
    db.commit()

    checks.schedule_account_check("claude-code", first)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    assert _continues(db, thread) == []


@pytest.mark.parametrize("signed_in", [True, None], ids=("signed-in", "no-answer"))
async def test_nothing_goes_on_unless_the_vendor_says_the_login_ended(chat, signed_in):
    db, thread, first, _second = chat(signed_in=signed_in)

    _end(db)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_in"
    assert _continues(db, thread) == []


@pytest.mark.parametrize("signed_out_first", [False, True])
async def test_with_rollover_off_nothing_is_queued(chat, signed_out_first):
    db, thread, first, _second = chat(rollover=False)
    if signed_out_first:
        sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    _end(db)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    assert _continues(db, thread) == [] and _turns(db, thread) == [("error", first)]


@pytest.mark.parametrize("signed_out_first", [False, True])
async def test_with_no_other_ready_account_nothing_is_queued(chat, signed_out_first):
    db, thread, first, second = chat()
    harness_usage.record_limited(provider="claude-code", receipt=receipt_of("claude-code", second, db=db),
                                 reason="five_hour_limit", resets_at=RESET, source="discovery", db=db)
    db.commit()
    if signed_out_first:
        sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    _end(db)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    assert _continues(db, thread) == [] and _turns(db, thread) == [("error", first)]


@pytest.mark.parametrize("signed_out_first", [False, True])
async def test_a_turn_the_person_stopped_does_not_go_on(chat, signed_out_first):
    db, thread, first, _second = chat()
    if signed_out_first:
        sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    _end(db, outcome="cancelled", error=None)
    await _settle()

    assert _continues(db, thread) == [] and _turns(db, thread) == [("cancelled", first)]


async def test_an_input_already_waiting_answers_instead_of_a_continue(chat):
    db, thread, _first, _second = chat()

    _end(db)
    accept_thread_input(thread, role="user", content="go on", intent="apply_now", message_id="mine", db=db)
    await _settle()

    assert _continues(db, thread) == []


async def test_a_second_ended_login_moves_on_until_no_account_is_left(chat):
    db, thread, first, second = chat()
    _end(db)
    await _settle()
    turn = db.execute("SELECT id FROM active_turns WHERE thread_id=? AND status='running'", (thread,)).fetchone()[0]

    _end(db, turn)
    await _settle()

    assert get_account(second, db=db)["state"] == "signed_out"
    assert len(_continues(db, thread)) == 1  # nowhere left to go: it stops, visibly
    assert _turns(db, thread) == [("error", first), ("error", second)]


@pytest.mark.parametrize("signed_out_first", [False, True])
async def test_a_turn_a_restart_ended_is_left_to_its_own_recovery(chat, signed_out_first):
    from infra.thread_recovery import RESTART_TURN_ERROR

    db, thread, first, _second = chat()
    if signed_out_first:
        sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    _end(db, error=RESTART_TURN_ERROR)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    assert _continues(db, thread) == []


async def test_a_turn_that_ran_on_an_older_login_does_not_go_on(chat):
    """The person signed in again after the Turn failed: a later end of that new login isn't the Turn's."""
    from connections.vendor_accounts import set_account_state

    db, thread, first, _second = chat(signed_in=True)
    _end(db)
    await _settle()
    for state in ("signed_out", "signed_in"):
        set_account_state(first, state, expected_revision=get_account(first, db=db)["revision"], db=db)
    db.commit()

    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)
    await _settle()

    assert get_account(first, db=db)["state"] == "signed_out"
    assert _continues(db, thread) == []


async def test_chats_the_login_did_not_stop_never_reach_the_write_lock(chat, monkeypatch):
    """Finding the stopped chats is one read by index, before the write; other bound chats cost it nothing."""
    from infra import ended_login_continue as ended

    db, thread, first, _second = chat(signed_in=True)
    _end(db)
    await _settle()
    for n in range(30):
        db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) "
                   "VALUES (?,'user','claude-code/test','t','t')", (f"idle-{n}",))
        db.execute("INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) "
                   "VALUES (?,'claude-code',?)", (f"idle-{n}", first))
    db.commit()
    asked = []
    monkeypatch.setattr(ended, "queue_ended_login_continue",
                        lambda _db, _turn, thread_id: asked.append(thread_id) or False)

    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    assert asked == [thread]
    plan = " | ".join(row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + ended._STOPPED_SQL, (first,)))
    assert "SCAN t" not in plan and "SCAN active_turns" not in plan, plan


async def test_a_chat_since_moved_to_another_account_is_left_alone(chat):
    from connections.account_moves import commit_move
    from infra.database import write_transaction

    db, thread, first, second = chat(signed_in=True)
    _end(db)
    await _settle()
    with write_transaction(db, scope="test_move") as connection:
        commit_move(thread, "claude-code", second, "account_pinned", db=connection)

    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)
    await _settle()

    assert _continues(db, thread) == []


async def test_a_chat_that_moves_between_the_read_and_the_write_is_left_alone(chat, monkeypatch):
    from connections.account_moves import commit_move
    from infra import ended_login_continue as ended
    from infra.database import write_transaction

    db, thread, first, second = chat(signed_in=True)
    _end(db)
    await _settle()
    read = ended._stopped_turns

    def read_then_move(receipt, answered_at):
        stopped = read(receipt, answered_at)
        with write_transaction(db, scope="test_move") as connection:
            commit_move(thread, "claude-code", second, "account_pinned", db=connection)
        return stopped

    monkeypatch.setattr(ended, "_stopped_turns", read_then_move)
    asked = []
    monkeypatch.setattr(ended, "queue_ended_login_continue", lambda *args: asked.append(args) or False)

    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    assert asked == []


async def test_an_account_the_person_chose_during_the_turn_takes_the_work(chat):
    from connections.account_moves import hold_pending_account

    db, thread, first, second = chat()
    hold_pending_account(thread, "claude-code", second, db=db)
    db.commit()
    sign_out_expired(receipt_of("claude-code", first, db=db), db=db)

    _end(db)
    await _settle()

    assert len(_continues(db, thread)) == 1
    assert _turns(db, thread) == [("error", first), ("running", second)]
