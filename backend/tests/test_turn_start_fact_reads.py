"""One idle claim answers each account fact once, except a probe's, which writes an account row."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_account_hold_projection import _count_reads, _family
from test_admit_fact_reads import NOW, THREAD, _audit, _freeze, _seed
from vendor_account_fixtures import accounts, default_id, default_receipt, default_subject, vendors  # noqa: F401

SONNET = "claude-code/sonnet"


def _queue(db, thread_id, *message_ids):
    from infra.input_admission import accept_thread_input

    for message_id in message_ids:
        accept_thread_input(thread_id, role="user", content="work", intent="apply_now",
                            message_id=message_id, created_at=NOW, db=db)
    db.commit()


def test_recovery_claim_reads_an_account_once_for_many_queued_inputs(vendors, monkeypatch):
    from infra.thread_recovery import recover_threads

    db, accounts_by_provider = vendors
    _freeze(monkeypatch)
    source, _model = _seed(db, "codex", accounts_by_provider["codex"], "bound")
    _queue(db, THREAD, "first", "second", "third")
    calls, reads = _count_reads(monkeypatch)

    recovered = recover_threads(boot_epoch="boot", recovered_at=NOW, successor_id=lambda _thread: "turn", db=db)

    assert len(recovered.batches) == 1
    of_source = ("account_id", source["id"])
    assert len([key for key in _family(calls, "get_account") if of_source in key[3]]) >= 3
    assert len([key for key in _family(reads, "get_account") if of_source in key[3]]) == 1


def test_rollover_claim_serves_no_stale_answer_and_records_the_moved_account(vendors, monkeypatch):
    from infra.database import write_transaction
    from infra.thread_inputs import start_idle_turn

    db, accounts_by_provider = vendors
    destination = accounts_by_provider["codex"]
    _freeze(monkeypatch)
    _seed(db, "codex", destination, "rollover")
    _queue(db, THREAD, "first", "second")
    verify, hits = _audit(monkeypatch)

    with write_transaction(db, scope="parity_owner"):
        batch = start_idle_turn(THREAD, turn_id="turn", boot_epoch="boot", started_at=NOW, db=db)
        checked = verify()

    assert batch is not None and checked and hits
    turn = db.execute("SELECT vendor_account_id FROM active_turns WHERE id='turn'").fetchone()
    assert turn["vendor_account_id"] == destination["id"]
    assert db.execute("SELECT 1 FROM messages WHERE thread_id=? AND role='system'", (THREAD,)).fetchone()


@pytest.mark.usefixtures("signed_in_defaults")
def test_probe_claim_reads_the_account_row_it_wrote(isolated_db, monkeypatch):
    import infra.connection_limit_release as release
    import infra.thread_inputs as inputs
    from connections import fact_memo, harness_usage
    from connections.vendor_accounts import get_account
    from infra.database import get_db

    db = get_db()
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('probe','user',?,'t','t')",
               (SONNET,))
    db.commit()
    reset = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    harness_usage.record_limited(provider="claude-code", reason="weekly", resets_at=reset, scope_model="sonnet",
                                 source="test", db=db, receipt=default_receipt("claude-code", db=db))
    _queue(db, "probe", "waiting")
    identity = default_id("claude-code", db=db)
    probe = release.LimitProbe(default_subject("claude-code", "sonnet", db=db), reset, "sweep")
    stored = "SELECT updated_at FROM vendor_accounts WHERE id=?"
    before = db.execute(stored, (identity,)).fetchone()[0]
    real_claim, real_turn_account = release.claim_probe, inputs.turn_account_id
    claimed, served = [], []

    def claim(*args, **kwargs):
        assert not fact_memo.in_scope()
        claimed.append(real_claim(*args, **kwargs))
        return claimed[-1]

    def turn_account(thread_id, model, *, db):
        served.append((get_account(identity, db=db)["updated_at"], db.execute(stored, (identity,)).fetchone()[0]))
        return real_turn_account(thread_id, model, db=db)

    monkeypatch.setattr(release, "claim_probe", claim)
    monkeypatch.setattr(inputs, "turn_account_id", turn_account)

    assert inputs.start_idle_turn("probe", turn_id="turn", boot_epoch="boot", started_at=NOW,
                                  connection_limit_probe=probe, db=db) is not None
    assert claimed == [True]
    [(answer, row)] = served
    assert answer == row != before


def test_admit_reads_an_account_once_across_the_hold_check_and_the_claim(vendors, monkeypatch):
    from infra.thread_driver import admit_input

    db, accounts_by_provider = vendors
    _freeze(monkeypatch)
    source, _model = _seed(db, "codex", accounts_by_provider["codex"], "bound")
    calls, reads = _count_reads(monkeypatch)

    admission = admit_input(THREAD, role="user", content="hello", intent="apply_now", message_id="input",
                            turn_id="turn", boot_epoch="boot", admitted_at=NOW, db=db)

    assert admission.batch is not None
    of_source = ("account_id", source["id"])
    assert len([key for key in _family(reads, "get_account") if of_source in key[3]]) == 1


@pytest.mark.parametrize("claimed_by", ["recovery", "idle_drive"])
def test_work_a_recovery_or_idle_drive_claim_starts_never_reads_its_memo(vendors, monkeypatch, claimed_by):
    """A check the claim submits, its database job and a thread it starts all read current rows."""
    import asyncio
    import threading

    from connections import fact_memo, harness_usage_check
    from connections.vendor_accounts import get_account
    from infra import app_loop
    from infra.database import get_db
    from infra.db_async import run_in_db
    from infra.thread_execution import drive_idle_thread
    from infra.thread_recovery import recover_threads

    db, accounts_by_provider = vendors
    _freeze(monkeypatch)
    destination = accounts_by_provider["codex"]
    _seed(db, "codex", destination, "rollover")
    _queue(db, THREAD, "waiting")
    # An unread destination: rollover finds nowhere to go and asks for a usage check.
    db.execute("UPDATE vendor_accounts SET usage_json=NULL WHERE id=?", (destination["id"],))
    db.commit()
    seen: dict[str, object] = {}
    finished = threading.Event()

    def read_around_a_write():
        connection = get_db()
        get_account(destination["id"], db=connection)
        connection.execute("UPDATE vendor_accounts SET name='Renamed' WHERE id=?", (destination["id"],))
        connection.commit()
        return fact_memo.in_scope(), get_account(destination["id"], db=connection)["name"]

    async def check(_provider, _account_id):
        try:
            seen["task"] = fact_memo.in_scope()
            thread = threading.Thread(target=lambda: seen.update(thread=fact_memo.in_scope()))
            thread.start()
            thread.join()
            seen["job"] = await run_in_db(read_around_a_write)
        finally:
            finished.set()

    submitted = []

    def schedule(provider, account_id, **_options):
        submitted.append(fact_memo.in_scope())
        if len(submitted) == 1:
            app_loop.submit(check(provider, account_id))

    monkeypatch.setattr(harness_usage_check, "schedule_account_check", schedule)
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    app_loop.capture(loop)
    try:
        if claimed_by == "recovery":
            recover_threads(boot_epoch="boot", recovered_at=NOW, successor_id=lambda _thread: "turn")
        else:
            asyncio.run_coroutine_threadsafe(drive_idle_thread(THREAD), loop).result(30)
        assert submitted and all(submitted), "the claim no longer schedules a check with its memo open"
        assert finished.wait(30)
    finally:
        app_loop.clear()
        loop.call_soon_threadsafe(loop.stop)
        runner.join(10)
        loop.close()
    assert seen == {"task": False, "thread": False, "job": (False, "Renamed")}
