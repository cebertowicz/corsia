"""An agent's explicit account choice moves an idle thread and is refused for a busy one."""
import pytest

from connections.account_policy import AccountAdmissionError, thread_binding
from connections.account_selection import bind_model_account
from infra.model_switches import request_switch
from vendor_account_fixtures import _accept, _configured, accounts, set_legacy_policy  # noqa: F401


def _choose(db, account_id):
    """The write delegate_set_model makes: the same model, an explicit account."""
    return request_switch('destination', 'codex/test', operation_id='op', requested_at='2026-12-01T00:00:00+00:00',
                          actor_kind='agent', actor_id='actor', account_id=account_id, db=db)


def _bound(db):
    return thread_binding('destination', 'codex', db=db)['account_id']


def _moves(db):
    return db.execute("SELECT COUNT(*) FROM messages WHERE json_extract(metadata, '$.type')='account_switch'").fetchone()[0]


@pytest.mark.parametrize('rollover', [True, False])
def test_idle_thread_held_on_a_limited_account_moves_to_a_ready_one(accounts, monkeypatch, rollover):
    db, first, second, _events = _configured(accounts, monkeypatch, enabled=rollover)
    _accept(db, 'held-input')
    assert _bound(db) == first['id']
    _choose(db, second['id'])
    assert _bound(db) == second['id']
    assert _moves(db) == 1
    assert db.execute("SELECT switch_operation_id FROM threads WHERE id='destination'").fetchone()[0] is None


def test_choosing_the_account_it_is_on_changes_nothing(accounts, monkeypatch):
    db, first, _second, _events = _configured(accounts, monkeypatch, enabled=False)
    _choose(db, first['id'])
    assert (_bound(db), _moves(db)) == (first['id'], 0)


def test_thread_with_a_running_turn_is_refused_and_keeps_its_account(accounts, monkeypatch):
    db, first, second, _events = _configured(accounts, monkeypatch, enabled=False)
    _accept(db, 'running-input')
    db.execute("INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,boot_epoch,vendor_account_id) "
               "VALUES ('turn','destination',0,'codex/test','running','t','test',?)", (first['id'],))
    db.commit()
    with pytest.raises(Exception, match='account_change_requires_idle'):
        _choose(db, second['id'])
    assert (_bound(db), _moves(db)) == (first['id'], 0)


@pytest.mark.parametrize('state', ['archived', 'paused'])
def test_inactive_thread_is_refused(accounts, monkeypatch, state):
    db, first, second, _events = _configured(accounts, monkeypatch, enabled=False)
    db.execute("UPDATE threads SET lifecycle_state=? WHERE id='destination'", (state,))
    db.commit()
    with pytest.raises(Exception, match='account_change_requires_idle'):
        _choose(db, second['id'])
    assert (_bound(db), _moves(db)) == (first['id'], 0)


def test_an_account_the_project_does_not_permit_is_refused(accounts, monkeypatch):
    db, first, _second, _events = _configured(accounts, monkeypatch, enabled=False)
    outside = accounts[1]  # the Default is not in the project's allowlist
    with pytest.raises(AccountAdmissionError):
        _choose(db, outside['id'])
    assert (_bound(db), _moves(db)) == (first['id'], 0)


def test_an_account_the_acting_agents_project_turns_off_is_refused(accounts, monkeypatch):
    db, first, second, _events = _configured(accounts, monkeypatch, enabled=False)
    set_legacy_policy('actor-project', 'codex', allowlist=[first['id']], default_account_id=first['id'], db=db)
    with pytest.raises(AccountAdmissionError, match='account_project_denied'):
        _choose(db, second['id'])
    assert (_bound(db), _moves(db)) == (first['id'], 0)


def test_a_choice_with_no_acting_agent_does_not_move_a_bound_chat(accounts, monkeypatch):
    db, first, second, _events = _configured(accounts, monkeypatch, enabled=False)
    with pytest.raises(AccountAdmissionError):
        bind_model_account('destination', 'codex/test', account_id=second['id'], db=db)
    assert (_bound(db), _moves(db)) == (first['id'], 0)


def test_the_moved_thread_takes_its_next_turn_on_the_new_account(accounts, monkeypatch):
    from infra.thread_inputs import start_idle_turn

    db, _first, second, _events = _configured(accounts, monkeypatch, enabled=False)
    _accept(db, 'held-input')
    held = start_idle_turn('destination', turn_id='before', boot_epoch='test', started_at='t', db=db)
    assert getattr(held, 'reason', None) == 'usage_limit'  # held on the limited account
    _choose(db, second['id'])
    assert start_idle_turn('destination', turn_id='after', boot_epoch='test', started_at='t', db=db) is not None
    assert db.execute("SELECT vendor_account_id FROM active_turns WHERE id='after'").fetchone()[0] == second['id']


@pytest.mark.asyncio
async def test_the_tool_reports_the_account_it_moved_the_thread_to(accounts, monkeypatch):
    from tools import delegation
    from tools.delegation_model import DelegateSetModelTool

    db, _first, second, _events = _configured(accounts, monkeypatch, enabled=False)

    async def in_db(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(delegation, '_require_context', lambda _kwargs: ('actor', {'user_id': 'user'}))
    monkeypatch.setattr('llm.delegation_model.eligible_switch_model', lambda model, **_kwargs: (model, None))
    monkeypatch.setattr('tools.delegation_model.run_in_db', in_db)
    monkeypatch.setattr('infra.db_async.run_in_db', in_db)
    result = await DelegateSetModelTool().execute('destination', 'codex/test', account_id=second['id'], _thread_id='actor')
    assert '"ok": true' in result and f'"account_id": "{second["id"]}"' in result
    assert _bound(db) == second['id']
