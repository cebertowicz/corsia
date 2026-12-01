"""Regression: automatic account assignments spread rather than concentrate."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from connections.account_policy import select_account
from vendor_account_fixtures import accounts, vendors  # noqa: F401


@pytest.fixture(params=['codex', 'claude-code'])
def three_accounts(request, vendors):
    from connections.vendor_accounts import add_account, set_account_state

    db, rows = vendors
    provider = request.param
    if provider == 'codex':
        from connections.vendor_accounts import list_accounts
        accounts_for_provider = list_accounts(provider=provider, db=db)
    else:
        third = add_account(provider, 'Third', db=db)
        set_account_state(third['id'], 'signed_in', expected_revision=0, db=db)
        from connections.vendor_accounts import list_accounts
        accounts_for_provider = list_accounts(provider=provider, db=db)
        db.execute("INSERT INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,created_at,updated_at) "
                   "VALUES ('claude-code/test','Test','claude-code/test','claude-code','test','claude-code','t','t')")
        db.commit()
    assert len(accounts_for_provider) == 3
    return db, provider, accounts_for_provider


@pytest.mark.parametrize('usage', ['unread', 'one_limited'])
def test_model_aware_fresh_placement_spreads_eligible_accounts(three_accounts, usage):
    from connections import harness_usage
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt

    db, provider, rows = three_accounts
    model = f'{provider}/test'
    for index, account in enumerate(rows):
        receipt = capture_receipt(provider, account_id=account['id'], db=db)
        assert mark_discovery(account['id'], receipt=receipt, status='ready',
                              models={model: {'available': True}}, db=db)
        db.commit()
        if usage == 'one_limited':
            if index == 0:
                harness_usage.record_limited(provider=provider, receipt=receipt, reason='usage_limit',
                                             resets_at='2099-01-01T00:00:00+00:00',
                                             source='rate_limit_update', db=db)
            else:
                harness_usage.record_allowed(provider=provider, receipt=receipt, source='discovery', db=db)
    selected = []
    for number in range(6):
        thread_id = f'fresh-{number}'
        db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user',?,'t','t')",
                   (thread_id, model))
        db.commit()
        selected.append(select_account(thread_id, provider, model=model, db=db))
    expected = [2, 2, 2] if usage == 'unread' else [0, 3, 3]
    assert [selected.count(account['id']) for account in rows] == expected


def test_automatic_bindings_spread_across_three_accounts(three_accounts, isolated_db):
    db, provider, accounts_for_provider = three_accounts
    model = f'{provider}/test'
    db.executemany(
        "INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user',?,'t','t')",
        ((f'spread-{number}', model) for number in range(6)),
    )
    db.commit()
    barrier = Barrier(2)

    def bind(numbers):
        connection = sqlite3.connect(str(isolated_db), timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            barrier.wait(timeout=10)
            return [select_account(f'spread-{number}', provider, db=connection) for number in numbers]
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(bind, (range(0, 3), range(3, 6))))
    selected = sum(results, [])
    assert {account['id']: selected.count(account['id']) for account in accounts_for_provider} == {
        account['id']: 2 for account in accounts_for_provider
    }


@pytest.mark.parametrize('state,counted', [
    ('idle', True), ('paused', True), ('standing', True), ('worker', True),
    ('pending', True), ('settled', False), ('archived', False), ('dormant', False),
    ('inactive', False), ('historical', False),
])
def test_present_assignment_states_drive_placement(three_accounts, state, counted):
    db, provider, account_rows = three_accounts
    ordered = sorted(account_rows, key=lambda row: (row['created_at'], row['id']))
    first, second, third = [row['id'] for row in ordered]
    model = f'{provider}/test'
    other = 'claude-code' if provider == 'codex' else 'codex'
    other_model = f'{other}/test'
    db.execute("INSERT OR IGNORE INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,created_at,updated_at) "
               "VALUES (?,'Other',?,?,'test',?,'t','t')", (other_model, other_model, other, other))
    for identity, account in [('first-1', first), ('first-2', first), ('second-1', second), ('third-1', third)]:
        db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user',?,'t','t')", (identity, model))
        db.execute('INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)', (identity, provider, account))
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('subject','user',?,'t','t')", (model,))
    db.execute('INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)', ('subject', provider, second))
    updates = {
        'standing': "agent_enabled=1,agent_status='active'",
        'worker': "spawned_by='actor'",
        'settled': "archived_at='t',archived_reason='assignment_settled'",
        'archived': "archived_at='t',archived_reason='user'",
        'dormant': "lifecycle_state='dormant',dormant_at='t'",
        'inactive': "agent_enabled=1,agent_status='inactive'",
    }
    if state in updates:
        db.execute('UPDATE threads SET ' + updates[state] + " WHERE id='subject'")
    if state == 'historical':
        db.execute("UPDATE threads SET model=? WHERE id='subject'", (other_model,))
    if state == 'pending':
        db.execute("UPDATE threads SET pending_model=? WHERE id='subject'", (other_model,))
        db.execute("UPDATE thread_vendor_accounts SET pending_account_id=? WHERE thread_id='subject' AND provider=?", (third, provider))
    if state == 'paused':
        db.commit()
        import plans.service as service
        import plans.boundary as boundary
        from plans.boundary import PlanActor
        plan = service.ensure_plan('thread', 'subject', db=db)
        boundary.mutate(plan.id, 'pause', {'expected_revision': service._plan_row(db, plan.id)['revision']},
                        actor=PlanActor(None, 'user', None, kind='user'), provenance='test.account_spread',
                        mutation_id='pause-subject', db=db)
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('new','user',?,'t','t')", (model,))
    db.commit()
    assert select_account('new', provider, db=db) == (third if counted else second)


def test_limit_moves_spread_across_other_accounts(three_accounts, isolated_db, monkeypatch):
    from connections import account_moves, account_rollover, harness_usage
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt
    from connections.provider_policy import set_policy
    from infra.database import write_transaction
    from infra.input_admission import accept_thread_input

    db, provider, account_rows = three_accounts
    source, first, second = account_rows
    model = f'{provider}/test'
    monkeypatch.setattr(account_moves, '_publish', lambda *_args: None)
    for account in account_rows:
        receipt = capture_receipt(provider, account_id=account['id'], db=db)
        mark_discovery(account['id'], receipt=receipt, status='ready',
                       models={model: {'available': True, 'resolved_identity': 'synthetic'}}, db=db)
        db.commit()
        if account['id'] == source['id']:
            harness_usage.record_limited(provider=provider, receipt=receipt, reason='usage_limit',
                                         resets_at='2099-01-01T00:00:00+00:00', source='rate_limit_update', db=db)
        else:
            harness_usage.record_allowed(provider=provider, receipt=receipt, source='discovery', db=db)
    set_policy(None, provider, rollover=True, disabled=[], expected_revision=0, db=db)
    for number in range(6):
        thread_id = f'roll-{number}'
        db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user',?,'t','t')", (thread_id, model))
        db.execute('INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)',
                   (thread_id, provider, source['id']))
        db.commit()
        accept_thread_input(thread_id, role='user', content='work', intent='apply_now', message_id=f'msg-{number}', db=db)
    barrier = Barrier(2)

    def move(numbers):
        connection = sqlite3.connect(str(isolated_db), timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            barrier.wait(timeout=10)
            destinations = []
            for number in numbers:
                with write_transaction(connection, scope='test_rollover'):
                    plan = account_rollover.plan_rollover(f'roll-{number}', eligible_rows=[{'id': f'msg-{number}'}], db=connection)
                    assert plan is not None
                    destinations.append(plan['destination_id'])
                    assert account_rollover.commit_rollover(plan, db=connection) is not None
            return destinations
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        selected = sum(pool.map(move, (range(3), range(3, 6))), [])
    assert {first['id']: selected.count(first['id']), second['id']: selected.count(second['id'])} == {
        first['id']: 3, second['id']: 3,
    }


def test_saved_order_is_inert_and_stale_route_write_ignores_it(accounts):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.provider_policy import router
    from infra.auth import require_user
    from connections.provider_policy import policy_payload

    db, first, second, third = accounts
    old_order = json.dumps([third['id'], second['id'], first['id']])
    db.execute("INSERT INTO provider_policies(project_id,provider_key,rollover,order_json,disabled_json,revision) "
               "VALUES (NULL,'codex',0,?,'[]',0)", (old_order,))
    db.commit()
    policy = next(row for row in policy_payload(None, db=db)['providers'] if row['provider_key'] == 'codex')
    expected = [row['id'] for row in sorted((first, second, third), key=lambda row: (row['created_at'], row['id']))]
    assert [unit['id'] for unit in policy['units']] == expected
    assert 'order' not in policy
    assert select_account('destination', 'codex', db=db) == expected[0]
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: {'id': 'user'}
    with TestClient(app) as client:
        response = client.put('/api/provider-policy/codex', json={
            'expected_revision': 0, 'rollover': False, 'disabled': [], 'order': ['invalid-stale-account'],
        })
    assert response.status_code == 200
    assert 'order' not in response.json()
    assert db.execute("SELECT order_json FROM provider_policies WHERE project_id IS NULL AND provider_key='codex'").fetchone()[0] == old_order


def test_sole_unready_account_is_not_ready_in_catalog(three_accounts):
    from connections.provider_policy import set_policy
    from llm.account_catalog import project_accounts

    db, provider, accounts_for_provider = three_accounts
    sole, *others = accounts_for_provider
    db.execute("UPDATE vendor_accounts SET state='signed_out' WHERE id=?", (sole['id'],))
    db.commit()
    set_policy(None, provider, rollover=False, disabled=[item['id'] for item in others], expected_revision=0, db=db)
    model = f'{provider}/test'
    row = {'id': model, 'litellm_model': model, 'connection': provider, 'status': 'ready',
           'context_window': 999, 'capabilities': {}, 'resolved_identity': None}
    result = project_accounts([row], db=db)[0]
    assert len(result['runs_on']) == 1
    assert result['runs_on'][0]['selected'] is True
    assert result['runs_on'][0]['status'] == 'unavailable'
