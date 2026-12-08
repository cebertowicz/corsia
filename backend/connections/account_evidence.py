"""Account-owned discovery and projection metadata, with no credential material."""
from __future__ import annotations

import copy
import json

from connections.account_home import missing_home_reason
from connections.account_receipts import ReceiptFence, receipt_is_current
from connections.vendor_accounts import get_account
from infra.time import utc_now_iso


def _with_defaults(record: dict, account: dict) -> dict:
    record.setdefault('version', 1)
    record.setdefault('login_seq', 0)
    record.setdefault('login_revision', account['revision'])
    record.setdefault('auth_state', 'unknown')
    record.setdefault('discovery', {'status': 'unknown', 'cause': None, 'observed_at': None,
                                  'harness_version': None, 'receipt': None,
                                  'cache_receipt': None, 'models': {}})
    record.setdefault('auth_projection', {'failed': None, 'stale': [], 'homes': {}})
    # ``None`` is not a verdict: an account nobody has checked yet has no opinion about its login.
    record.setdefault('check', None)
    return record


def discovery_record(account: dict) -> dict:
    """The account's discovery record with defaults filled, as a private copy to change."""
    raw = account.get('discovery')
    return _with_defaults(copy.deepcopy(raw) if isinstance(raw, dict) else {}, account)


def discovery_view(account: dict) -> dict:
    """The same record for a reader: only the top level is copied, so nothing in it may be changed.

    A reader of one answer (readiness, a model's availability) must not pay a deep copy of
    every discovered model per call; a caller that mutates takes ``discovery_record``.
    """
    raw = account.get('discovery')
    return _with_defaults(dict(raw) if isinstance(raw, dict) else {}, account)


def current_ready_discovery(account: dict) -> dict | None:
    """Return an account's ready discovery only for its current login."""
    from connections.account_receipts import account_receipt

    if account['state'] != 'signed_in':
        return None
    receipt = account_receipt(account)
    discovery = discovery_view(account)['discovery']
    if receipt is None or discovery.get('status') != 'ready' or discovery.get('receipt') != {
        'account_revision': receipt.account_revision, 'login_seq': receipt.login_seq,
    }:
        return None
    return discovery


def store_record(account_id: str, record: dict, *, db) -> None:
    """Only the canonical account transaction may publish this private record."""
    db.execute('UPDATE vendor_accounts SET discovery_json=? WHERE id=?',
               (json.dumps(record, sort_keys=True), account_id))


def invalidate_discovery(account: dict, *, login_seq: int, auth_state: str, db) -> None:
    record = discovery_record(account)
    record.update(login_seq=login_seq, login_revision=account['revision'], auth_state=auth_state)
    record['discovery'] = {'status': 'unknown', 'cause': None, 'observed_at': None,
                           'harness_version': None, 'receipt': None,
                           'cache_receipt': None, 'models': {}}
    store_record(account['id'], record, db=db)


def change_login(account: dict, *, revision: int, db) -> None:
    """A new explicit login invalidates receipts and retains managed cleanup evidence."""
    record = discovery_record(account)
    generation = record['login_seq'] + 1
    projection = record['auth_projection']
    stale = projection['stale']
    for home in projection['homes'].values():
        stale.append({key: home[key] for key in ('source', 'destination', 'home', 'kind')} | {
            'old_login_seq': home['login_seq'], 'cleanup_login_seq': generation,
            'cleanup_revision': revision, 'phase': 'pending', 'at': utc_now_iso()})
    for item in stale:
        if item['phase'] == 'pending':
            item.update(cleanup_login_seq=generation, cleanup_revision=revision)
    record.update(login_seq=generation, login_revision=revision, auth_state='known')
    record['discovery'] = {'status': 'unknown', 'cause': None, 'observed_at': None,
                           'harness_version': None, 'receipt': None,
                           'cache_receipt': None, 'models': {}}
    record['auth_projection'] = {'failed': None, 'stale': stale, 'homes': {}}
    store_record(account['id'], record, db=db)


def mark_discovery(account_id: str, *, receipt: ReceiptFence, status: str,
                   cause: str | None = None, models: dict | None = None,
                   harness_version: str | None = None, cache_receipt: dict | None = None,
                   reason: str | None = None, db) -> bool:
    """Publish pending/success/failure only for the captured lifecycle AND login.

    A failure's ``reason`` is the line a person reads about it; the next success clears it.
    """
    if not receipt_is_current(receipt, db=db) or receipt.account_id != account_id:
        return False
    account = get_account(account_id, db=db)
    record = discovery_record(account)
    fence = {'account_revision': receipt.account_revision, 'login_seq': receipt.login_seq}
    last = record['discovery']
    if status == 'failed' and last.get('status') == 'ready' and last.get('receipt') == fence:
        # A run that cannot finish says nothing new about this login's models: the last good
        # discovery stays until a later run succeeds, and the failure rides along beside it.
        last['refresh_failure'] = {'cause': cause, 'reason': reason, 'observed_at': utc_now_iso()}
        store_record(account_id, record, db=db)
        return True
    record['discovery'] = {'status': status, 'cause': cause, 'reason': reason, 'observed_at': utc_now_iso(),
                           'harness_version': harness_version,
                           'receipt': {'account_revision': receipt.account_revision, 'login_seq': receipt.login_seq},
                           'cache_receipt': cache_receipt, 'models': models or {}}
    store_record(account_id, record, db=db)
    return True


def _fence(receipt: ReceiptFence) -> dict:
    return {'account_revision': receipt.account_revision, 'login_seq': receipt.login_seq}


def current_check(account: dict) -> dict | None:
    """The account's login-check record for its current login, or ``None`` when it has none.

    A record written for another login is not evidence: a new sign-in bumps ``login_seq``, so
    an old failure fences itself out with no clearing code anywhere.
    """
    from connections.account_receipts import account_receipt

    receipt = account_receipt(account)
    if receipt is None:
        return None
    check = discovery_view(account).get('check')
    return check if isinstance(check, dict) and check.get('receipt') == _fence(receipt) else None


def check_verdict(account: dict) -> bool | None:
    """Whether the account's last completed login check succeeded: ``None`` when none has run.

    Only a check that reached its vendor answers at all: an unfinished check stores nothing, so
    ``None`` covers both an account signed in before this record existed and one never checked.
    """
    check = current_check(account)
    return None if check is None else check.get('ok') is True


def mark_check(account_id: str, receipt: ReceiptFence, *, ok: bool, db) -> bool:
    """Publish the outcome of the account's last completed login check, fenced to its login.

    This is the only writer of that verdict, and only a check that reached its vendor calls it.
    ``ok`` is True when the read proved the login answered; nothing here reads an error string.
    """
    if not receipt_is_current(receipt, db=db) or receipt.account_id != account_id:
        return False
    record = discovery_record(get_account(account_id, db=db))
    record['check'] = {'ok': bool(ok), 'observed_at': utc_now_iso(), 'receipt': _fence(receipt)}
    store_record(account_id, record, db=db)
    return True


# Readiness consumes the projection owner's stored failure without reinterpretation.
def readiness_reason(account: dict, *, model: str | None = None) -> str | None:
    """One evaluator for claim, catalog and batched advisory readers.

    Reads stored records, plus at most two stats of the account's source home
    (``missing_home_reason``); never a vendor or network call.
    """
    from connections.account_receipts import account_receipt

    record = discovery_view(account)
    # An account whose homes cannot launch is held before its receipt is read: the
    # same rule launch validation applies, so a hold never lifts on a home launch refuses.
    if reason := missing_home_reason(account):
        return reason
    receipt = account_receipt(account)
    if receipt is None:
        return 'account_model_not_discovered'
    projection = record['auth_projection']
    failed = projection['failed']
    if isinstance(failed, dict) and (
            failed.get('account_revision'), failed.get('login_seq')) == (
            receipt.account_revision, receipt.login_seq):
        return failed['cause']
    if any(item.get('phase') == 'pending' for item in projection['stale']):
        return 'codex_auth_projection_changed'
    # A check that reached its vendor and did not prove the login answers for the whole account:
    # ready means the last real use or check succeeded, whatever the failure said. Absence of a
    # check is not absence of evidence: discovery made through this login stands on its own.
    check = record.get('check')
    if isinstance(check, dict) and check.get('receipt') == _fence(receipt) and check.get('ok') is not True:
        return 'account_login_unverified'
    discovery = record['discovery']
    if discovery.get('status') != 'ready' or discovery.get('receipt') != _fence(receipt):
        return 'account_model_not_discovered'
    if model is not None and model not in discovery.get('models', {}):
        return 'account_model_not_discovered'
    return None
