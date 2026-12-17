"""A disposable fork is never started on an account at its usage limit.

``admit_fork`` freezes the fork's account through the detached-operation owner, which checks the
account's lifecycle, project policy and login but not its usage. It now also asks the one
per-account decision the picker, a turn and the reviewer use (``account_model_status``). Synthetic
accounts only: no vendor call, login or secret is touched.
"""
from __future__ import annotations

import pytest

from connections.account_policy import AccountAdmissionError
from tests.test_account_operations_homes import _launched_session, _target
from vendor_account_fixtures import accounts, vendors  # noqa: F401


def _request(provider, row, tmp_path):
    from core.checkpoint_types import CheckpointProviderForkRequest

    return CheckpointProviderForkRequest('checkpoint', 'destination', _target(provider), 'instruction', None,
                                         str(tmp_path), vendor_account_id=row['id'], vendor_account_bound=True)


def _limit(db, provider, row):
    from connections import harness_usage
    from connections.account_receipts import capture_receipt

    harness_usage.record_limited(provider=provider, receipt=capture_receipt(provider, account_id=row['id'], db=db),
                                 reason='usage_limit', resets_at='2099-01-01T00:00:00+00:00',
                                 source='rate_limit_update', db=db)
    db.commit()


@pytest.mark.parametrize('provider', ['codex', 'claude-code'])
def test_a_fork_takes_a_ready_account_and_refuses_one_at_its_usage_limit(vendors, tmp_path, provider):
    from core.fork_account import admit_fork

    db, row, _session = _launched_session(vendors, provider, tmp_path)

    admitted = admit_fork(_request(provider, row, tmp_path))
    assert admitted.vendor_account_id == row['id'] and admitted.vendor_launch is not None

    _limit(db, provider, row)
    with pytest.raises(AccountAdmissionError) as refused:
        admit_fork(_request(provider, row, tmp_path))
    assert refused.value.reason == 'usage_limited'
    # It only refuses: no other account is chosen and no binding changes.
    bound = db.execute("SELECT account_id FROM thread_vendor_accounts WHERE thread_id='destination' AND provider=?",
                       (provider,)).fetchone()
    assert bound['account_id'] == row['id']
