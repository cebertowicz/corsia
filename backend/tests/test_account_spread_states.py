"""Account projection preserves the current turn across vendor and choice states."""
import pytest

from connections.account_policy import turn_account
from connections.vendor_accounts import list_accounts
from vendor_account_fixtures import accounts, vendors  # noqa: F401


@pytest.mark.parametrize('provider', ['codex', 'claude-code'])
@pytest.mark.parametrize('axis', ['same', 'other', 'never'])
@pytest.mark.parametrize('state', ['idle', 'running', 'held'])
def test_selection_state_matrix(vendors, provider, axis, state):
    db, _ = vendors
    other = 'claude-code' if provider == 'codex' else 'codex'
    current = provider if axis == 'same' else other
    for name in ('codex', 'claude-code'):
        model = f'{name}/test'
        db.execute("INSERT OR IGNORE INTO models(id,display_name,litellm_model,provider,provider_model_id,harness,created_at,updated_at) "
                   "VALUES (?,'Test',?,?,'test',?,'t','t')", (model, model, name, name))
    target_accounts = list_accounts(provider=provider, db=db)
    current_account = list_accounts(provider=current, db=db)[0]['id']
    target_account = current_account if axis == 'same' else target_accounts[0]['id']
    target_choice = next(item['id'] for item in target_accounts if item['id'] != target_account)
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('matrix','user',?,'t','t')",
               (f'{current}/test',))
    db.execute('INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)',
               ('matrix', current, current_account))
    if axis == 'other':
        db.execute('INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,?,?)',
                   ('matrix', provider, target_account))
    if state in ('running', 'held'):
        db.execute("INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,boot_epoch,vendor_account_id) "
                   "VALUES ('matrix-turn','matrix',0,?,'running','t','test',?)", (f'{current}/test', current_account))
    if state == 'held':
        db.execute("UPDATE threads SET pending_model=? WHERE id='matrix'", (f'{provider}/test',))
        if axis != 'never':
            db.execute("UPDATE thread_vendor_accounts SET pending_account_id=? WHERE thread_id='matrix' AND provider=?",
                       (target_choice, provider))
    db.commit()

    def snapshot():
        return (
            tuple(db.execute("SELECT model,pending_model,runtime_context_epoch,execution_epoch FROM threads WHERE id='matrix'").fetchone()),
            [tuple(row) for row in db.execute("SELECT provider,account_id,pending_account_id FROM thread_vendor_accounts WHERE thread_id='matrix' ORDER BY provider")],
            [tuple(row) for row in db.execute("SELECT model,status,vendor_account_id FROM active_turns WHERE thread_id='matrix'")],
            [tuple(row) for row in db.execute("SELECT id,metadata FROM messages WHERE thread_id='matrix'")],
        )

    before = snapshot()
    selected, _ = turn_account(provider, thread_id='matrix', model=f'{provider}/test', db=db)
    if state == 'held' and axis != 'never':
        assert selected == target_choice
    elif axis != 'never':
        assert selected == target_account
    else:
        assert selected in {item['id'] for item in target_accounts}
    assert snapshot() == before


def test_unbound_readiness_is_an_advisory_preview(accounts):
    from connections import read_account_readiness
    from connections.account_policy import select_account
    from vendor_account_fixtures import _known_default, ready

    db, default, second, third = accounts
    _known_default(db, default)
    ready(db, second)
    ready(db, third)
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('occupied','user','codex/test','t','t')")
    db.execute("INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES ('occupied','codex',?)", (default['id'],))
    db.commit()
    before = tuple(db.iterdump())
    queries = []
    db.set_trace_callback(queries.append)
    try:
        assert read_account_readiness(['destination'], db=db)['destination'] == {'ready': True, 'cause': None}
    finally:
        db.set_trace_callback(None)
    assert all(query.startswith(('SELECT ', 'WITH ')) and 'usage_json' not in query for query in queries)
    assert tuple(db.iterdump()) == before
    selected = select_account('destination', 'codex', model='codex/test', db=db)
    assert selected in {second['id'], third['id']} and selected != default['id']


def test_usage_limited_sole_account_can_have_ready_advisory(accounts):
    from connections import harness_usage, read_account_readiness
    from connections.provider_policy import set_policy
    from llm.account_catalog import account_model_status
    from llm.model_status import harness_base_row
    from vendor_account_fixtures import _known_default, receipt_of
    from connections.vendor_accounts import get_account

    db, default, second, third = accounts
    _known_default(db, default)
    set_policy('destination-project', 'codex', rollover=False, disabled=[second['id'], third['id']],
               expected_revision=0, db=db)
    harness_usage.record_limited(provider='codex', receipt=receipt_of('codex', default['id'], db=db),
                                 reason='usage_limit', resets_at='2099-01-01T00:00:00+00:00',
                                 source='rate_limit_update', db=db)
    assert read_account_readiness(['destination'], db=db)['destination']['ready']
    decision = account_model_status(get_account(default['id'], db=db), harness_base_row('codex/test', db=db),
                                    project_ids=['destination-project'], db=db)
    assert (decision['status'], decision['status_reason']) == ('unavailable', 'usage_limited')


@pytest.mark.parametrize('signed_out', [False, True])
def test_sole_account_readiness_and_placement_agree(accounts, signed_out):
    from connections import read_account_readiness
    from connections.account_policy import AccountAdmissionError, select_account
    from connections.provider_policy import set_policy
    from llm.account_catalog import project_accounts
    from vendor_account_fixtures import _known_default

    db, default, second, third = accounts
    _known_default(db, default)
    set_policy('destination-project', 'codex', rollover=False, disabled=[second['id'], third['id']],
               expected_revision=0, db=db)
    if signed_out:
        db.execute("UPDATE vendor_accounts SET state='signed_out' WHERE id=?", (default['id'],))
        db.commit()
    readiness = read_account_readiness(['destination'], db=db)['destination']
    row = {'id': 'codex/test', 'litellm_model': 'codex/test', 'connection': 'codex', 'status': 'ready',
           'context_window': 999, 'capabilities': {}, 'resolved_identity': None}
    projected = project_accounts([row], thread_id='destination', db=db)[0]['runs_on']
    assert len(projected) == 1 and projected[0]['selected']
    assert readiness['ready'] is (not signed_out)
    assert (projected[0]['status'] == 'ready') is (not signed_out)
    if signed_out:
        with pytest.raises(AccountAdmissionError):
            select_account('destination', 'codex', model='codex/test', db=db)
    else:
        assert select_account('destination', 'codex', model='codex/test', db=db) == default['id']


def test_a_stored_order_is_inert_for_lists_display_placement_and_writes(accounts):
    from connections.account_policy import select_account
    from connections.provider_policy import effective_policy, ordered_accounts, policy_payload, set_policy
    from vendor_account_fixtures import _known_default, ready

    db, default, second, third = accounts
    _known_default(db, default)
    ready(db, second)
    ready(db, third)
    stable = [row['id'] for row in sorted((default, second, third), key=lambda row: (row['created_at'], row['id']))]
    reversed_bytes = '["%s", "%s", "%s"]' % (stable[2], stable[1], stable[0])
    db.execute("INSERT INTO provider_policies(project_id,provider_key,rollover,order_json,disabled_json,revision) "
               "VALUES (NULL,'codex',1,?,'[]',1)", (reversed_bytes,))
    db.commit()
    policy = effective_policy(None, 'codex', db=db)
    assert 'order' not in policy
    assert [row['id'] for row in ordered_accounts('codex', policy, db=db)] == stable
    units = next(item for item in policy_payload(None, db=db)['providers'] if item['provider_key'] == 'codex')['units']
    assert [unit['id'] for unit in units] == stable
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES ('occupied','user','codex/test','t','t')")
    db.execute("INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES ('occupied','codex',?)",
               (stable[0],))
    db.commit()
    assert select_account('destination', 'codex', model='codex/test', db=db) == stable[1]
    set_policy(None, 'codex', rollover=False, disabled=[], expected_revision=1, db=db)
    assert db.execute("SELECT order_json FROM provider_policies WHERE project_id IS NULL AND provider_key='codex'"
                      ).fetchone()[0] == reversed_bytes


def test_one_candidate_is_placed_without_reading_assignments():
    from connections.account_spread import ranked_accounts

    only = {'id': 'sole', 'created_at': 't'}
    # A database that cannot be read proves the single-candidate path never queries it.
    assert ranked_accounts([only], 'codex', user_id=None, db=None) == [only]
