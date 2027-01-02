"""Ready means ready: an account's login is ready only while its last check succeeded (#3566).

Steve's rule, one rule, no edge cases: a failed or unknown check, or a Turn that ended in
error, takes an account out of ready, out of selection and out of rollover destinations
until a check passes. Nothing here reads an error string. The readiness evaluator, the
catalog projection, the recheck scheduler, the Turn terminal and rollover are the real
owners; only the vendor's control process, the binary lookup and the clock are substituted.
"""
from __future__ import annotations

import asyncio

import pytest

from connections import account_moves, account_rollover, harness_usage
from connections.account_evidence import (
    check_verdict, discovery_record, mark_check, mark_discovery, readiness_reason,
)
from connections.account_holds import model_account_hold, refresh_account_holds
from connections.account_policy import select_account
from connections.account_receipts import capture_receipt
from connections.vendor_accounts import get_account
from test_provider_sources import _err, _ok, _stream
from vendor_account_fixtures import (  # noqa: F401
    MODEL, THREAD, _accept, _ready, _row, _start, accounts, claude, receipt_of, set_legacy_policy,
)

pytestmark = pytest.mark.real_harness_cli

RESET = "2099-01-01T00:00:00+00:00"
UNVERIFIED = "account_login_unverified"
CATALOG_ROW = {"id": "codex/test", "litellm_model": "codex/test", "connection": "codex",
               "status": "ready", "context_window": 999, "capabilities": {},
               "resolved_identity": "synthetic"}


def _stored_check(db, account_id) -> dict | None:
    """The account's stored login-check evidence, exactly as its evidence record holds it."""
    return discovery_record(get_account(account_id, db=db)).get("check")


def _mark_ready(db, provider, account_id):
    receipt = capture_receipt(provider, account_id=account_id, db=db)
    assert mark_discovery(account_id, receipt=receipt, status="ready",
                          models={MODEL: {"available": True, "resolved_identity": "test-1"}}, db=db)
    db.commit()
    return receipt


def _bound(claude):
    """The Claude thread's own account: signed in, ready discovery, never checked.

    The thread is already bound to it, so no test has to rebind while a Turn runs."""
    db = claude.db
    refresh_account_holds(claude.first, db=db)
    db.commit()
    return claude.first


def _catalog_entry(db, thread_id, account_id, model=MODEL, provider="claude-code"):
    from llm.account_catalog import project_accounts

    row = dict(CATALOG_ROW, id=model, litellm_model=model, connection=provider)
    entries = project_accounts([row], thread_id=thread_id, db=db)[0]["runs_on"]
    return next(item for item in entries if item["account_id"] == account_id)


async def _clean_flight(monkeypatch):
    """No earlier test's single flight or throttle reaches this one, and none of this one's outlives it."""
    from connections import harness_usage_check as checks

    monkeypatch.setattr(checks, "_CHECKS", {})
    monkeypatch.setattr(checks, "_LAST_STARTED", {})
    monkeypatch.setattr(checks, "_NEW_LOGIN_PENDING", set())


# ------------------------------------------------------------------- readiness evidence


async def test_an_account_this_build_never_checked_reads_ready_and_is_asked(claude):
    """Update safety: a signed-in account with no stored check keeps its old answer.

    Every account signed in before this change, and every fresh sign-in, has no check on
    record. It must read ready, hold nothing and say nothing, so agents on a working
    account keep running across the update; the account is asked, not judged.
    """
    from connections.harness_usage_check import limited_accounts

    db, subject = claude.db, _bound(claude)
    account = get_account(claude.first, db=db)

    assert _stored_check(db, subject) is None
    assert check_verdict(account) is None
    assert readiness_reason(account, model=MODEL) is None
    assert model_account_hold(THREAD, MODEL, db=db) is None
    assert db.execute("SELECT COUNT(*) FROM thread_vendor_account_holds").fetchone()[0] == 0
    entry = _catalog_entry(db, THREAD, subject)
    assert (entry["status"], entry["status_reason"], entry["selected"]) == ("ready", None, True)

    from infra.database import write_transaction
    from infra.input_admission import accept_thread_input
    accept_thread_input(THREAD, role='user', content='first-input', intent='apply_now',
                        message_id='first-input', db=db)
    with write_transaction(db, scope='test_refresh_account_holds'):
        refresh_account_holds(subject, db=db)
    assert _row(db, "first-input")["delivery_error"] is None
    # The first read after the update asks it, and a process's first check is never throttled.
    assert ("claude-code", subject) in limited_accounts(db=db)


async def test_a_failed_login_check_takes_the_account_out_of_ready_until_one_passes(claude):
    """One failed check for the current login: not ready, not selected, held with the old notice."""
    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)

    assert mark_check(subject, receipt, ok=False, db=db)
    db.commit()
    refresh_account_holds(subject, db=db)
    db.commit()

    assert check_verdict(get_account(subject, db=db)) is False
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED
    entry = _catalog_entry(db, THREAD, subject)
    assert (entry["status"], entry["status_reason"]) == ("unavailable", UNVERIFIED)
    assert model_account_hold(THREAD, MODEL, db=db) == UNVERIFIED
    assert [tuple(row) for row in db.execute(
        "SELECT provider,account_id,reason FROM thread_vendor_account_holds")] == [
        ("claude-code", subject, UNVERIFIED)]

    # The same read answering again is the only thing that clears it: no clearing code.
    assert mark_check(subject, receipt, ok=True, db=db)
    db.commit()
    refresh_account_holds(subject, db=db)
    db.commit()
    assert check_verdict(get_account(subject, db=db)) is True
    assert readiness_reason(get_account(subject, db=db), model=MODEL) is None
    assert model_account_hold(THREAD, MODEL, db=db) is None


async def test_a_new_sign_in_clears_a_failed_check(claude):
    """A new login is a new receipt, so the old failure fences itself out."""
    from connections.account_evidence import change_login

    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    assert mark_check(subject, receipt, ok=False, db=db)
    db.commit()
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED

    account = get_account(subject, db=db)
    change_login(account, revision=account["revision"] + 1, db=db)
    db.commit()
    # The record stays for the login that failed and stops being evidence for this one.
    assert _stored_check(db, subject)["ok"] is False
    assert check_verdict(get_account(subject, db=db)) is None
    _mark_ready(db, "claude-code", subject)
    assert readiness_reason(get_account(subject, db=db), model=MODEL) is None
    assert _catalog_entry(db, THREAD, subject)["status"] == "ready"


# -------------------------------------------------------------- the real recheck (`_check`)


async def _settle_detached_verify():
    """The sign-in verify runs after the check answers; wait for it on this loop."""
    import asyncio
    from infra.background_tasks import background_tasks

    loop = asyncio.get_running_loop()
    await asyncio.gather(*[t for t in list(background_tasks) if t.get_loop() is loop and not t.done()])


async def _recheck(claude, monkeypatch, outcome):
    """One canonical control read, with only the vendor's control process and binary faked."""
    from connections import claude_discovery
    from connections import harness_usage_check as checks

    async def control(_binary, _frames, **_kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def binary(_provider):
        return "/synthetic/claude"

    monkeypatch.setattr(claude_discovery, "run_claude_control", control)
    monkeypatch.setattr(checks, "_binary_for", binary)
    await _clean_flight(monkeypatch)
    await checks._check("claude-code", claude.first)
    await _settle_detached_verify()


@pytest.mark.parametrize("prior", ["none", "passed", "failed"])
@pytest.mark.parametrize("outcome", [
    RuntimeError("Claude Code list_models timed out"),
    RuntimeError("Claude Code list_models failed: exited 1"),
    b"",
], ids=("raised", "nonzero-exit", "no-reply"))
async def test_a_check_that_cannot_finish_never_records_a_pass(claude, monkeypatch, prior, outcome):
    """An unfinished check proves nothing: the stored verdict is unchanged, never ok.

    Under host load a control read can time out or fail outright. That must never invent a
    pass and must never turn "we could not look" into a stored verdict, so the account keeps
    the answer it had — unready where a check had failed, ready where none had run — and is
    asked again.
    """
    from connections import harness_usage_check as checks

    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    if prior != "none":
        assert mark_check(subject, receipt, ok=prior == "passed", db=db)
    db.commit()
    before = _stored_check(db, subject)
    ready_before = readiness_reason(get_account(subject, db=db), model=MODEL)

    await _recheck(claude, monkeypatch, outcome)

    assert _stored_check(db, subject) == before
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == ready_before
    # What the account did learn is kept as the unknown it is, never as a verdict.
    usage = harness_usage.stored_usage(provider="claude-code", account_id=subject, db=db)
    assert usage["last_check"]["outcome"] == "unknown"
    # An account with no verdict, or a failed one, is asked again; one that passed is left alone.
    assert (("claude-code", subject) in checks.limited_accounts(db=db)) == (prior != "passed")


@pytest.mark.parametrize(("status", "cause", "verdict"), [
    ("ready", None, "pass"),
    ("failed", "account_discovery_failed", "error"),
    ("failed", "connection_unavailable", "error"),
    ("failed", "connection_not_found", "error"),
])
async def test_a_codex_refresh_that_did_not_finish_is_no_answer(monkeypatch, status, cause, verdict):
    """A refresh that did not finish cannot tell a refused login from a host that never asked: no answer."""
    from types import SimpleNamespace

    from connections import harness_models
    from connections import harness_usage_check as checks

    async def refresh(*_args, **_kwargs):
        return SimpleNamespace(status=status, cause=cause)

    async def note(*_args, **_kwargs):
        return None

    monkeypatch.setattr(harness_models, "refresh_provider", refresh)
    monkeypatch.setattr(checks, "_check_failed", note)

    assert await checks._check_codex("codex", SimpleNamespace(account_id="a")) == verdict


@pytest.mark.parametrize("prior", ["none", "passed", "failed"])
async def test_a_cancelled_check_stores_nothing(claude, monkeypatch, prior):
    """Shutdown cancels a check mid-read: that is no answer, so the stored verdict stays as it was."""
    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    if prior != "none":
        assert mark_check(subject, receipt, ok=prior == "passed", db=db)
    db.commit()
    before = _stored_check(db, subject)

    with pytest.raises(asyncio.CancelledError):
        await _recheck(claude, monkeypatch, asyncio.CancelledError())

    assert _stored_check(db, subject) == before


async def test_a_limit_that_lifts_on_the_read_that_clears_a_failed_check_still_releases_its_heads(claude, monkeypatch):
    """The login is proved ready before the usage lands, so the lifted limit's effects are not skipped."""
    db, subject = claude.db, _bound(claude)
    limited = {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 100, "resets_at": RESET}}}
    allowed = {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 10, "resets_at": RESET}}}
    await _recheck(claude, monkeypatch, _stream(_ok("corsia-usage", limited)))
    receipt = receipt_of("claude-code", subject, db=db)
    assert mark_check(subject, receipt, ok=False, db=db)  # a Turn error since failed the check
    db.commit()
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED

    released = []
    monkeypatch.setattr("infra.connection_limit_drive.schedule_scope_release", released.append)
    await _recheck(claude, monkeypatch, _stream(_ok("corsia-usage", allowed)))

    assert _stored_check(db, subject)["ok"] is True
    assert len(released) == 1


async def test_the_whole_recheck_call_failing_records_no_verdict(claude, monkeypatch):
    """When the recheck cannot even capture its login, no verdict of any kind is stored."""
    from connections import harness_usage_check as checks

    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    assert mark_check(subject, receipt, ok=True, db=db)
    db.commit()
    before = _stored_check(db, subject)

    def cannot_capture(_provider, _account_id, **_kwargs):
        raise OSError("control process could not be started")

    monkeypatch.setattr(checks, "_capture", cannot_capture)
    await _clean_flight(monkeypatch)
    await checks._check("claude-code", subject)

    assert _stored_check(db, subject) == before
    assert check_verdict(get_account(subject, db=db)) is True
    assert readiness_reason(get_account(subject, db=db), model=MODEL) is None


async def test_a_completed_read_that_does_not_answer_clears_ready(claude, monkeypatch):
    """An unknown read proves nothing: the login stops being ready until a check passes."""
    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    assert mark_check(subject, receipt, ok=True, db=db)
    db.commit()

    await _recheck(claude, monkeypatch, _stream(_err("corsia-usage", "usage unavailable")))

    assert _stored_check(db, subject)["ok"] is False
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED
    assert _catalog_entry(db, THREAD, subject)["status"] == "unavailable"

    # A limit is not an unverified login: the same read answering "limited" proves the login.
    await _recheck(claude, monkeypatch, _stream(_ok("corsia-usage", {
        "rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 100, "resets_at": RESET}},
    })))
    assert _stored_check(db, subject)["ok"] is True
    assert readiness_reason(get_account(subject, db=db), model=MODEL) is None


def _vendor_says(monkeypatch, signed_in):
    """Only the vendor's status command is substituted: what ``claude auth status`` would answer."""
    from connections import account_controls

    calls = []

    async def binary(_provider):
        return "/synthetic/claude"

    async def status(provider, home, _binary):
        calls.append((provider, home))
        return signed_in, {}, None if signed_in is not None else "vendor_status_unreadable"

    monkeypatch.setattr(account_controls, "_binary", binary)
    monkeypatch.setattr(account_controls, "_vendor_status", status)
    return calls


def _stale_good_usage(db, subject):
    """The last good read from before the login expired: allowed and usable."""
    harness_usage.record_allowed(provider="claude-code", receipt=receipt_of("claude-code", subject, db=db),
                                 source="discovery", db=db)
    db.commit()
    assert harness_usage.account_usage(
        harness_usage.stored_usage(provider="claude-code", account_id=subject, db=db),
        provider="claude-code")["usable"] is True


async def test_an_expired_login_whose_usage_stays_unknown_is_signed_out_by_the_check(claude, monkeypatch):
    """The Dec 3 case: every usage read says unknown, nothing else ever ran the sign-in verify.

    The failed check asks the vendor whether the login is signed in; a definite no moves the account
    to signed out (its row shows Sign in) and the last good usage no longer reads as usable.
    """
    db, subject = claude.db, _bound(claude)
    _stale_good_usage(db, subject)
    calls = _vendor_says(monkeypatch, False)

    await _recheck(claude, monkeypatch, _stream(_err("corsia-usage", "usage unavailable")))

    account = get_account(subject, db=db)
    assert account["state"] == "signed_out"
    assert len(calls) == 1
    assert harness_usage.stored_usage(provider="claude-code", account_id=subject, db=db) is None
    assert readiness_reason(account, model=MODEL) is not None


@pytest.mark.parametrize("vendor_answer", [True, None], ids=("vendor-signed-in", "vendor-unreadable"))
async def test_a_failed_check_signs_nobody_out_unless_the_vendor_says_so(claude, monkeypatch, vendor_answer):
    """Only a definite signed-out answer moves the account; the failed check still keeps it unready."""
    db, subject = claude.db, _bound(claude)
    calls = _vendor_says(monkeypatch, vendor_answer)

    await _recheck(claude, monkeypatch, _stream(_err("corsia-usage", "usage unavailable")))

    assert get_account(subject, db=db)["state"] == "signed_in"
    assert len(calls) == 1
    assert _stored_check(db, subject)["ok"] is False
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED


async def test_a_passing_or_unfinished_check_asks_the_vendor_nothing(claude, monkeypatch):
    """The verify rides only a check that stored a failure."""
    db, subject = claude.db, _bound(claude)
    calls = _vendor_says(monkeypatch, False)

    await _recheck(claude, monkeypatch, _stream(_ok("corsia-usage", {
        "rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": 10, "resets_at": RESET}},
    })))
    await _recheck(claude, monkeypatch, RuntimeError("Claude Code list_models timed out"))

    assert calls == []
    assert get_account(subject, db=db)["state"] == "signed_in"


async def test_a_caller_joined_on_the_check_never_waits_on_the_sign_in_verify(claude, monkeypatch):
    """The check answers inside the control read's own bound; the vendor status read follows it."""
    import asyncio

    from connections import account_controls, claude_discovery
    from connections import harness_usage_check as checks

    db, subject = claude.db, _bound(claude)
    release = asyncio.Event()

    async def status(_provider, _home, _binary):
        await release.wait()
        return False, {}, None

    async def binary(_provider):
        return "/synthetic/claude"

    async def control(_binary, _frames, **_kwargs):
        return _stream(_err("corsia-usage", "usage unavailable"))

    monkeypatch.setattr(account_controls, "_binary", binary)
    monkeypatch.setattr(account_controls, "_vendor_status", status)
    monkeypatch.setattr(claude_discovery, "run_claude_control", control)
    monkeypatch.setattr(checks, "_binary_for", binary)
    await _clean_flight(monkeypatch)

    verdict, _ = await asyncio.wait_for(checks._check("claude-code", claude.first), timeout=5)

    assert verdict == "fail"
    assert get_account(subject, db=db)["state"] == "signed_in"
    release.set()
    await _settle_detached_verify()
    assert get_account(subject, db=db)["state"] == "signed_out"


async def test_the_verify_never_signs_out_a_newer_login_than_the_one_that_failed(claude, monkeypatch):
    """The sign-out is fenced to the login the check read, as the Turn-end sign-out is."""
    from connections import account_controls
    from connections.account_evidence import change_login

    db, subject = claude.db, _bound(claude)
    old = receipt_of("claude-code", subject, db=db)
    account = get_account(subject, db=db)
    change_login(account, revision=account["revision"] + 1, db=db)
    db.commit()
    calls = _vendor_says(monkeypatch, False)

    assert await account_controls.verify_login(old) is None
    assert calls == []
    assert get_account(subject, db=db)["state"] == "signed_in"


# ----------------------------------------------------------------- selection and moves


def _unverified_pair(fixture, monkeypatch, *, rollover=True):
    """A codex scope whose first account's login check failed and whose second is allowed."""
    db, _default, first, second = fixture
    for account in (first, second):
        _ready(db, account)
    set_legacy_policy("destination-project", "codex", allowlist=[first["id"], second["id"]],
                      default_account_id=first["id"], switch_on_limit=rollover, db=db)
    select_account("destination", "codex", db=db)
    harness_usage.record_allowed(provider="codex", receipt=receipt_of("codex", second["id"], db=db),
                                 source="discovery", db=db)
    assert mark_check(first["id"], receipt_of("codex", first["id"], db=db), ok=False, db=db)
    db.commit()
    published = []
    monkeypatch.setattr(account_moves, "_publish", published.append)
    return db, first, second, published


def _move(db):
    from infra.thread_inputs import _claimable_prefix

    prefix = _claimable_prefix(db, "destination", movable=True)
    if prefix is None:
        return None
    return account_rollover.commit_rollover(
        account_rollover.plan_rollover("destination", eligible_rows=prefix[2], db=db), db=db)


async def test_an_unverified_account_is_never_a_rolled_onto_destination(accounts, monkeypatch):
    """A failed login check keeps an account out of the destination scan, usage allowed or not."""
    from llm.model_status import harness_base_row

    db, first, second, _published = _unverified_pair(accounts, monkeypatch)
    base = harness_base_row("codex/test", db=db)
    probes = []
    monkeypatch.setattr("connections.harness_usage_check.schedule_account_check", probes.append)

    # The unverified account is the source: the ready one along the order is the destination.
    assert account_rollover.rollover_destination("codex", first["id"], base, "destination-project", db=db) \
        == second["id"]
    # Turned round: the unverified account is the only candidate, and is not chosen or probed.
    harness_usage.record_limited(provider="codex", receipt=receipt_of("codex", second["id"], db=db),
                                 reason="five_hour_limit", resets_at=RESET, source="discovery", db=db)
    db.commit()
    assert account_rollover.rollover_destination("codex", second["id"], base, "destination-project", db=db) is None
    assert probes == []
    assert _catalog_entry(db, "destination", first["id"], model="codex/test", provider="codex")["status"] \
        == "unavailable"


async def test_a_thread_on_an_unverified_account_moves_when_rollover_is_on(accounts, monkeypatch):
    """Rollover on: the person's queued input moves to a ready account of the same provider."""
    db, first, second, published = _unverified_pair(accounts, monkeypatch)
    _accept(db, "m")

    batch = _start(db, "first")  # the real claim: it plans and commits the move, then claims the Turn

    assert batch is not None
    assert db.execute("SELECT account_id FROM thread_vendor_accounts WHERE thread_id='destination'"
                      " AND provider='codex'").fetchone()[0] == second["id"]
    # The move line is the one CORSIA already writes; no new copy for a failed login.
    line = db.execute("SELECT content,metadata FROM messages WHERE thread_id='destination'"
                      " AND metadata LIKE '%account_switch%'").fetchone()
    assert line["content"].startswith("Moved to ")
    assert UNVERIFIED in line["metadata"]
    assert published and published[-1]["changed"] is True
    assert published[-1]["account_id"] == second["id"]
    assert model_account_hold("destination", "codex/test", db=db) is None


async def test_a_thread_holds_with_the_existing_notice_when_rollover_is_off(accounts, monkeypatch):
    """Rollover off: the input stays on its account and the person is told once, in old words."""
    db, first, _second, _published = _unverified_pair(accounts, monkeypatch, rollover=False)
    _accept(db, "m")

    assert _move(db) is None
    assert _start(db, "first") is None
    held = _row(db, "m")
    assert (held["delivery_state"], held["write_outcome"], held["delivery_error"]) == (
        "queued", "proved_no_write", UNVERIFIED)
    assert db.execute("SELECT account_id FROM thread_vendor_accounts WHERE thread_id='destination'"
                      " AND provider='codex'").fetchone()[0] == first["id"]
    assert db.execute("SELECT COUNT(*) FROM messages WHERE thread_id='destination'"
                      " AND metadata LIKE '%account_switch%'").fetchone()[0] == 0


# --------------------------------------------------------------------- recovery rechecks


async def test_the_picker_and_the_release_sweep_both_recheck_it(claude):
    """Recovery reuses the existing sweeps and their throttle: no new timer, poller or setting."""
    from connections.harness_usage_check import limited_accounts

    db, subject = claude.db, _bound(claude)
    receipt = receipt_of("claude-code", subject, db=db)
    others = [item for item in limited_accounts(db=db) if item[1] != subject]
    del others  # only this account's membership matters here

    # No check on record: the picker-open recheck asks it; the no-reset sweep leaves it.
    assert ("claude-code", subject) in limited_accounts(db=db)
    assert ("claude-code", subject) not in limited_accounts(no_reset_only=True, db=db)

    # A failed check: both lists carry it, so the existing throttle rechecks it until it passes.
    assert mark_check(subject, receipt, ok=False, db=db)
    db.commit()
    assert ("claude-code", subject) in limited_accounts(db=db)
    assert ("claude-code", subject) in limited_accounts(no_reset_only=True, db=db)

    # A passing check with nothing limited: it leaves both lists again.
    harness_usage.record_allowed(provider="claude-code", receipt=receipt, source="discovery", db=db)
    db.commit()
    assert mark_check(subject, receipt, ok=True, db=db)
    db.commit()
    assert ("claude-code", subject) not in limited_accounts(db=db)
    assert ("claude-code", subject) not in limited_accounts(no_reset_only=True, db=db)

    # A limit on a scope that names none of the account's models holds nothing, so it asks nothing.
    listed = next(iter(discovery_record(get_account(subject, db=db))["discovery"]["models"]))
    for scope, asked in (("overage_included", False), (listed.removeprefix("claude-code/"), True)):
        harness_usage.record_limited(provider="claude-code", reason="usage_limited", source="turn_error",
                                     resets_at="2100-01-01T00:00:00+00:00", scope_model=scope, receipt=receipt, db=db)
        db.commit()
        # One listed model's limit on a usable account: opening the picker asks again.
        assert (("claude-code", subject) in limited_accounts(db=db)) is asked
    assert ("claude-code", subject) not in limited_accounts(no_reset_only=True, db=db)


async def test_a_process_asks_an_account_once_and_the_next_ask_waits_the_throttle(claude, monkeypatch):
    """The scheduling owner is the single flight plus the five-minute throttle."""
    from connections import harness_usage_check as checks

    started = []

    async def counted(_provider, account_id):
        started.append(account_id)
        await asyncio.sleep(0)

    monkeypatch.setattr(checks, "_check", counted)
    await _clean_flight(monkeypatch)
    checks._schedule("claude-code", claude.first)
    assert checks.is_checking(claude.first)  # the first check in a process is never throttled
    checks._schedule("claude-code", claude.first)
    await asyncio.sleep(0.05)
    assert started == [claude.first]

    checks._CHECKS.clear()
    checks._schedule("claude-code", claude.first)  # still inside the throttle window
    await asyncio.sleep(0.05)
    assert started == [claude.first]


# ------------------------------------------------------------- a Turn error asks a check


def _turns_on_one_account(db, account_id, count):
    """N real claims, each a running Turn of the model on one account."""
    turns = []
    for index in range(count):
        thread = f"burst-{index}"
        db.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
                   "VALUES (?,'user',?,'destination-project','t','t')", (thread, MODEL))
        db.commit()
        select_account(thread, "claude-code", account_id=account_id, db=db)
        from infra.input_admission import accept_thread_input

        accept_thread_input(thread, role="user", content=f"ask-{index}", intent="apply_now",
                            message_id=f"ask-{index}", db=db)
        from infra.thread_inputs import start_idle_turn

        batch = start_idle_turn(thread, turn_id=f"burst-turn-{index}", boot_epoch="test",
                                started_at="t", db=db)
        assert batch is not None
        turns.append(f"burst-turn-{index}")
    db.commit()
    return turns


async def _counting_reads(monkeypatch):
    """Replace only the control read; the scheduler and the Turn terminal stay real."""
    from connections import harness_usage_check as checks
    from infra import app_loop

    reads = []

    async def counted(_provider, account_id):
        reads.append((_provider, account_id))
        await asyncio.sleep(0)

    monkeypatch.setattr(checks, "_check", counted)
    await _clean_flight(monkeypatch)
    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    return reads


async def test_every_thread_in_an_error_burst_asks_one_check_for_its_account(claude, monkeypatch):
    """One vendor check per account per error burst, never one per thread."""
    from infra.thread_driver import finish_turn

    reads = await _counting_reads(monkeypatch)
    turns = _turns_on_one_account(claude.db, claude.first, 4)

    for turn in turns:
        finish_turn(turn, outcome="error", error="the model refused the input", ended_at="t",
                    successor_turn_id=f"successor-{turn}", boot_epoch="test", db=claude.db)
    await asyncio.sleep(0.1)

    assert reads == [("claude-code", claude.first)]


async def test_an_error_inside_an_outer_transaction_keeps_its_work_and_asks_after_the_commit(claude, monkeypatch):
    """Boot recovery ends dead Turns inside its own transaction: asking must not disturb it."""
    from infra.database import write_transaction
    from infra.thread_driver import finish_turn

    reads = await _counting_reads(monkeypatch)
    turn = _turns_on_one_account(claude.db, claude.first, 1)[0]

    with write_transaction(claude.db, scope="outer_recovery") as connection:
        connection.execute("INSERT INTO threads(id,user_id,model,project_id,created_at,updated_at) "
                           "VALUES ('outer-work','user',?,'destination-project','t','t')", (MODEL,))
        finish_turn(turn, outcome="error", error="restart", ended_at="t",
                    successor_turn_id="successor-outer", boot_epoch="test", db=connection)
        assert connection.in_transaction  # the outer frame still owns its transaction
        await asyncio.sleep(0.1)
        assert reads == []  # nothing is asked while the transaction is uncommitted
    await asyncio.sleep(0.1)

    assert claude.db.execute("SELECT 1 FROM threads WHERE id='outer-work'").fetchone() is not None
    assert reads == [("claude-code", claude.first)]


def _claim_stamp(db, turn, message_id):
    """A Turn whose input the vendor took: delivered, with the login anchor its claim's own stamper wrote.

    A completed Turn releases an input it never delivered, and the anchor goes with it."""
    from infra.vendor_login import stamp_initial_claim

    db.execute("UPDATE messages SET active_turn_id=?,delivery_state='delivered',write_outcome='accepted' "
               "WHERE id=?", (turn, message_id))
    assert stamp_initial_claim(db, turn, message_id) is not None
    db.commit()


async def test_a_completed_turn_on_an_unready_account_clears_it_like_a_passing_check(claude, monkeypatch):
    """Ready means the last real use or check succeeded: a Turn that completed is a use that did."""
    from infra.thread_driver import finish_turn

    reads = await _counting_reads(monkeypatch)
    db, subject = claude.db, claude.first
    turn = _turns_on_one_account(db, subject, 1)[0]
    _claim_stamp(db, turn, "ask-0")
    receipt = receipt_of("claude-code", subject, db=db)
    assert mark_check(subject, receipt, ok=False, db=db)
    db.commit()
    refresh_account_holds(subject, db=db)
    db.commit()
    assert readiness_reason(get_account(subject, db=db), model=MODEL) == UNVERIFIED

    finish_turn(turn, outcome="completed", ended_at="t", successor_turn_id="successor-done",
                boot_epoch="test", db=db)
    await asyncio.sleep(0.1)

    assert _stored_check(db, subject)["ok"] is True
    assert readiness_reason(get_account(subject, db=db), model=MODEL) is None
    assert [tuple(row) for row in db.execute("SELECT 1 FROM thread_vendor_account_holds")] == []
    assert reads == []  # a success asks the vendor nothing


@pytest.mark.parametrize("outcome", ["completed", "cancelled"])
async def test_a_turn_end_that_is_not_a_success_on_a_failed_account_leaves_it_unready(claude, monkeypatch, outcome):
    """Only a completed Turn vouches; a stopped one says nothing about the login. No check, no record."""
    from infra.thread_driver import finish_turn

    await _counting_reads(monkeypatch)
    db, subject = claude.db, claude.first
    turn = _turns_on_one_account(db, subject, 1)[0]
    if outcome == "cancelled":
        receipt = receipt_of("claude-code", subject, db=db)
        assert mark_check(subject, receipt, ok=False, db=db)
        db.commit()
    before = _stored_check(db, subject)

    finish_turn(turn, outcome=outcome, ended_at="t", successor_turn_id="successor-x",
                boot_epoch="test", db=db)

    assert _stored_check(db, subject) == before
    if outcome == "completed":
        assert before is None  # an account never checked gains no record from an ordinary Turn


async def test_a_turn_the_person_stopped_asks_no_check(claude, monkeypatch):
    from infra.thread_driver import finish_turn

    reads = await _counting_reads(monkeypatch)
    turn = _turns_on_one_account(claude.db, claude.first, 1)[0]

    finish_turn(turn, outcome="cancelled", ended_at="t", successor_turn_id="successor",
                boot_epoch="test", db=claude.db)
    await asyncio.sleep(0.1)

    assert reads == []


async def test_no_error_text_has_to_match_for_the_account_to_be_asked(claude, monkeypatch):
    """No error-string list: any Turn error asks, whatever its text says."""
    from connections.auth_failure import auth_failure_kind
    from infra.thread_driver import finish_turn

    detail = "this login reached its time limit and cannot be renewed"
    assert auth_failure_kind("claude-code", detail) is None  # the old exact-text gate misses this
    reads = await _counting_reads(monkeypatch)
    turns = _turns_on_one_account(claude.db, claude.first, 2)

    for index, turn in enumerate(turns):
        finish_turn(turn, outcome="error", error=f"an unrelated failure {index}", ended_at="t",
                    successor_turn_id=f"successor-{index}", boot_epoch="test", db=claude.db)
    await asyncio.sleep(0.1)

    assert reads == [("claude-code", claude.first)]


# ------------------------------------------------- a new login is checked at once, on sign-in

def _signin_operation(account_id, *, duplicate_of=None):
    from types import SimpleNamespace

    return SimpleNamespace(provider="claude-code", account_id=account_id, duplicate_of=duplicate_of, bind=None)


def _discovery_ends(monkeypatch, status):
    """Only the vendor's model read is substituted; ``finish_signin`` and the scheduler are real."""
    from types import SimpleNamespace

    from connections import harness_models

    async def refresh(*_args, **_kwargs):
        return SimpleNamespace(status=status, cause=None)

    monkeypatch.setattr(harness_models, "refresh_provider", refresh)


async def test_a_fresh_sign_in_schedules_exactly_one_check(claude, monkeypatch):
    from connections.corsia_agent_account import finish_signin

    reads = await _counting_reads(monkeypatch)
    _discovery_ends(monkeypatch, "ready")
    receipt = receipt_of("claude-code", claude.first, db=claude.db)

    await finish_signin(_signin_operation(claude.first), receipt, "/bin/claude")
    await asyncio.sleep(0.1)

    assert reads == [("claude-code", claude.first)]


async def test_a_second_sign_in_call_for_the_same_login_starts_no_second_concurrent_check(claude, monkeypatch):
    from connections import harness_usage_check as checks
    from connections.corsia_agent_account import finish_signin
    from infra import app_loop

    started, release, running = [], asyncio.Event(), []

    async def held(_provider, account_id):
        started.append(account_id)
        running.append(account_id)
        await release.wait()
        running.remove(account_id)

    monkeypatch.setattr(checks, "_check", held)
    await _clean_flight(monkeypatch)
    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    _discovery_ends(monkeypatch, "ready")
    receipt = receipt_of("claude-code", claude.first, db=claude.db)

    await finish_signin(_signin_operation(claude.first), receipt, "/bin/claude")
    await asyncio.sleep(0.05)
    assert running == [claude.first]
    await finish_signin(_signin_operation(claude.first), receipt, "/bin/claude")  # the login repeated
    await asyncio.sleep(0.05)

    assert started == [claude.first] and running == [claude.first]  # one flight; the repeat joined it
    release.set()
    await asyncio.sleep(0.05)


async def test_a_sign_in_that_is_a_repeat_or_whose_discovery_did_not_finish_schedules_no_check(claude, monkeypatch):
    """Only a new login whose models were read ``ready`` is checked at once."""
    from connections.corsia_agent_account import finish_signin

    reads = await _counting_reads(monkeypatch)
    receipt = receipt_of("claude-code", claude.first, db=claude.db)

    _discovery_ends(monkeypatch, "failed")
    await finish_signin(_signin_operation(claude.first), receipt, "/bin/claude")
    _discovery_ends(monkeypatch, "ready")
    await finish_signin(_signin_operation(claude.first, duplicate_of="another-account"), receipt, "/bin/claude")
    await asyncio.sleep(0.1)

    assert reads == []
