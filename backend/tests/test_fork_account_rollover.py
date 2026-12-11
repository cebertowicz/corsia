"""A detached fork runs on the account a new turn of its model would take.

Where the project opted into rollover and the thread's bound account is at its usage limit,
the fork launches on the rollover destination, exactly as the thread's own next turn would.
Without the opt-in it stays on the bound account and admission refuses it, as before. The
thread's binding is never rewritten by a fork. These cases drive the real owners
(``fork_usage.bind_usage``, ``fork_account_id``, ``turn_account``, ``rollover_destination`` and
``admit_fork``); only a vendor's own control read is intercepted. Synthetic accounts only.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from vendor_account_fixtures import accounts  # noqa: F401  # the shared synthetic account scope

PROVIDER, MODEL, PROJECT, THREAD = "codex", "codex/test", "destination-project", "destination"


@dataclass(frozen=True)
class _Request:
    thread_id: str
    fork_id: str
    target: object
    vendor_account_id: str | None = None
    vendor_account_bound: bool = False
    vendor_account_receipt: object | None = None
    vendor_launch: object | None = None
    on_usage: object | None = None
    warm_source: object | None = None


def _target():
    return SimpleNamespace(harness=PROVIDER, catalog_id=MODEL, expected_reported_model=None, transport_model="test")


def _usable(db, account) -> None:
    from connections import harness_usage
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt

    receipt = capture_receipt(PROVIDER, account_id=account["id"], db=db)
    assert receipt is not None, account["id"]
    assert mark_discovery(account["id"], receipt=receipt, status="ready",
                          models={MODEL: {"available": True, "resolved_identity": "synthetic"}}, db=db)
    db.commit()
    harness_usage.record_allowed(provider=PROVIDER, receipt=receipt, source="discovery", db=db)
    db.commit()


def _limited(db, account) -> None:
    from connections import harness_usage
    from connections.account_receipts import capture_receipt

    harness_usage.record_limited(provider=PROVIDER,
                                 receipt=capture_receipt(PROVIDER, account_id=account["id"], db=db),
                                 reason="usage_limit", resets_at="2099-01-01T00:00:00+00:00",
                                 source="rate_limit_update", db=db)
    db.commit()


@pytest.fixture
def bound(accounts, monkeypatch):
    """The reviewer thread bound to the project Default, with a ready sibling beside it."""
    from connections import harness_usage_check

    monkeypatch.setattr(harness_usage_check, "schedule_account_check", lambda *_a, **_k: None)
    db, default, second, _third = accounts
    _usable(db, default)
    _usable(db, second)
    db.execute("INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)",
               (THREAD, PROVIDER, default["id"]))
    db.commit()
    return db, default, second


def _policy(db, default, second, *, switch: bool) -> None:
    from vendor_account_fixtures import set_legacy_policy

    set_legacy_policy(PROJECT, PROVIDER, allowlist=[default["id"], second["id"]],
                      default_account_id=default["id"], switch_on_limit=switch, db=db)
    db.commit()


def _bind(request: _Request, billed: list | None = None) -> _Request:
    from core import fork_usage

    async def unattributed(_request, _account):
        from infra.turn_usage_receipts import PLAN_FIELDS

        return dict.fromkeys(PLAN_FIELDS), ()

    async def record(_request, account_id, *_args):
        if billed is not None:
            billed.append(account_id)
        return False

    return asyncio.run(fork_usage.bind_usage(request, source="test", freeze_binding=unattributed,
                                             record_call=record))


def _binding(db) -> str:
    return db.execute("SELECT account_id FROM thread_vendor_accounts WHERE thread_id=? AND provider=?",
                      (THREAD, PROVIDER)).fetchone()["account_id"]


def test_rollover_on_and_bound_account_limited_the_fork_launches_on_the_destination(bound):
    from core.fork_account import admit_fork

    db, default, second = bound
    _policy(db, default, second, switch=True)
    _limited(db, default)

    billed: list = []
    request = _bind(_Request(THREAD, "fork-on", _target()), billed)
    assert request.vendor_account_id == second["id"] and request.vendor_account_bound

    admitted = admit_fork(request)  # claims the frozen destination and finds it ready for the model
    assert admitted.vendor_account_id == second["id"]
    assert _binding(db) == default["id"]  # a fork never rebinds its thread

    # Its usage is billed to the account it ran on.
    asyncio.run(admitted.on_usage("call-1", MODEL, {"input_tokens": 1, "output_tokens": 1}))
    assert billed == [second["id"]]


def test_rollover_off_keeps_the_bound_account_and_admission_refuses_it(bound):
    from connections.account_policy import AccountAdmissionError
    from core.fork_account import admit_fork

    db, default, second = bound
    _policy(db, default, second, switch=False)
    _limited(db, default)

    request = _bind(_Request(THREAD, "fork-off", _target()))
    assert request.vendor_account_id == default["id"]
    with pytest.raises(AccountAdmissionError):
        admit_fork(request)
    assert _binding(db) == default["id"]


def test_an_unlimited_bound_account_is_kept_even_with_rollover_on(bound):
    db, default, second = bound
    _policy(db, default, second, switch=True)

    request = _bind(_Request(THREAD, "fork-kept", _target()))
    assert request.vendor_account_id == default["id"]


@pytest.mark.parametrize("switch", [True, False])
def test_an_account_chosen_during_a_running_turn_is_not_taken_by_a_fork(bound, switch):
    """A person's mid-turn choice applies from the next claim; a fork keeps the bound account, as the fold gate checks."""
    db, default, second = bound
    _policy(db, default, second, switch=switch)
    db.execute("UPDATE thread_vendor_accounts SET pending_account_id=? WHERE thread_id=? AND provider=?",
               (second["id"], THREAD, PROVIDER))
    db.commit()

    request = _bind(_Request(THREAD, "fork-pending", _target()))
    assert request.vendor_account_id == default["id"]


def test_a_thread_whose_project_row_is_gone_is_refused(bound):
    from connections.account_policy import PROJECT_POLICY_MISSING, AccountAdmissionError
    from infra.vendor_turn_binding import fork_account_id

    db, _default, _second = bound
    db.execute("UPDATE threads SET project_id='no-such-project' WHERE id=?", (THREAD,))
    db.commit()

    with pytest.raises(AccountAdmissionError) as refused:
        fork_account_id(THREAD, PROVIDER, MODEL, db=db)
    assert refused.value.reason == PROJECT_POLICY_MISSING


@pytest.mark.parametrize("moved", [True, False])
def test_artifact_review_takes_a_warm_source_only_on_the_threads_own_account(bound, monkeypatch, moved):
    """The warm source is the reviewer's live session on its bound account; a moved review starts cold."""
    from core import artifact_review_runtime, fork_render

    db, default, second = bound
    captured = []

    async def capture(*_args, **_kwargs):
        captured.append(True)
        return None

    monkeypatch.setattr(fork_render, "capture_warm_fork_source", capture)
    request = SimpleNamespace(
        thread_id=THREAD, target=_target(), vendor_account_id=second["id"] if moved else default["id"],
        cold_source=SimpleNamespace(projection=SimpleNamespace(sealed_boundary=None)),
        binary=None, reasoning_effort=None,
    )
    assert asyncio.run(artifact_review_runtime._source(request)) is request
    assert captured == ([] if moved else [True])
