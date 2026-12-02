"""A sole account that has hit its usage limit never reads as ready to a person or an agent.

Readiness (``connections.read_account_readiness``) is deliberately blind to usage limits: rollover moves a
limited claim elsewhere, and a limit hold has its own recovery. So for a thread whose only account is
limited it still answers ready, and the words built from that answer must not claim more than it checked.
"""
from __future__ import annotations

from vendor_account_fixtures import accounts  # noqa: F401


def _sole_limited(accounts):
    from connections import harness_usage
    from connections.provider_policy import set_policy
    from vendor_account_fixtures import _known_default, receipt_of

    db, default, second, third = accounts
    _known_default(db, default)
    set_policy('destination-project', 'codex', rollover=False, disabled=[second['id'], third['id']],
               expected_revision=0, db=db)
    harness_usage.record_limited(provider='codex', receipt=receipt_of('codex', default['id'], db=db),
                                 reason='usage_limit', resets_at='2099-01-01T00:00:00+00:00',
                                 source='rate_limit_update', db=db)
    return db, default


def test_sole_limited_account_is_unavailable_in_the_catalog_and_the_words_do_not_say_ready(accounts):
    from connections import read_account_readiness
    from connections.vendor_accounts import get_account
    from llm.account_catalog import account_model_status
    from llm.model_status import harness_base_row
    from prompts.plan_wakes import (ACCOUNT_PENDING_RESUME_WAKE_TEMPLATE, account_readiness_detail,
                                    account_wake_fields)

    db, default = _sole_limited(accounts)

    readiness = read_account_readiness(['destination'], db=db)['destination']
    assert readiness == {'ready': True, 'cause': None}  # advisory: no lifecycle cause, limits not weighed
    decision = account_model_status(get_account(default['id'], db=db), harness_base_row('codex/test', db=db),
                                    project_ids=['destination-project'], db=db)
    assert (decision['status'], decision['status_reason']) == ('unavailable', 'usage_limited')

    state, fields = account_wake_fields(readiness)
    assert (state, fields) == ('pending_resume', {})
    for words in (account_readiness_detail(readiness),
                  ACCOUNT_PENDING_RESUME_WAKE_TEMPLATE.format(title='a step', model='codex/test')):
        assert 'signed in' in words and 'usage limit' in words
        assert 'is ready' not in words


def test_unread_and_not_ready_words_are_unchanged():
    from prompts import plan_wakes

    assert plan_wakes.account_readiness_detail(None) == plan_wakes.ACCOUNT_READINESS_UNREAD
    assert plan_wakes.account_readiness_detail({'ready': False, 'cause': 'account_signed_out'}).startswith(
        'Its account is not ready: it is signed out.')


def test_a_move_off_a_limited_source_offers_its_held_head(accounts, monkeypatch):
    from connections import harness_usage
    from connections.account_policy import select_account
    from connections.account_receipts import capture_receipt
    from connections.account_selection import rebind_idle_account
    from infra.database import write_transaction
    from infra.input_admission import accept_thread_input
    from infra.thread_inputs import start_idle_turn
    import infra.connection_limit_drive as limit_drive
    from vendor_account_fixtures import ready

    db, source, second, _third = accounts
    assert select_account('destination', 'codex', account_id=source['id'], db=db) == source['id']
    harness_usage.record_limited(
        provider='codex', receipt=capture_receipt('codex', account_id=source['id'], db=db),
        reason='usage_limit', resets_at='2099-01-01T00:00:00+00:00', source='rate_limit_update', db=db)
    ready(db, second)
    accept_thread_input('destination', role='user', content='input', intent='apply_now', message_id='input', db=db)
    assert type(start_idle_turn('destination', turn_id='held', boot_epoch='test', started_at='t',
                                db=db)).__name__ == 'HeldAdmission'
    scheduled = []
    monkeypatch.setattr(limit_drive, 'schedule_limited_heads', scheduled.append)

    with write_transaction(db, scope='test_move_off_limited_source') as connection:
        moved = rebind_idle_account('destination', second['id'], user_id='user', provider='codex', db=connection)

    assert moved['account_id'] == second['id'] and moved['changed']
    assert scheduled == [['destination']]
