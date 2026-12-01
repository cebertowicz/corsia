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
