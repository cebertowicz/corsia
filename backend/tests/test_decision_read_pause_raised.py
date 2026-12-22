"""One decision read by id: it reads back what the Needs-you queue would carry,
and still reads back when the queue leaves it out for a paused plan or item."""

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import attention, attention_decision
from plans import decisions
from tests.test_plan_decision_answer import _human, _mid, _thread_actor, _DbProxy, _immediate
from tests.test_plan_pause_defers_person_ask import (
    _lifecycle, _node_lifecycle, _raised_decision, db,  # noqa: F401
)


@pytest.mark.parametrize('pause_kind', ['plan', 'item'])
def test_paused_decision_remains_authorized_raised(db, pause_kind):
    plan, _source, decision = _raised_decision(db)
    if pause_kind == 'plan':
        _lifecycle(db, plan.id, 'pause')
    else:
        _node_lifecycle(db, plan.id, decision['node_id'], 'pause_node')
    rows = attention._authorized_raised(None, 'user-1', db=db)
    assert decision['id'] in {row['external_id'] for row in rows}


def test_paused_plan_decision_can_be_read(db, monkeypatch):
    plan, _source, decision = _raised_decision(db)
    expected = attention._queue_for('user-1', db=db)[0]
    _lifecycle(db, plan.id, 'pause')
    monkeypatch.setattr(attention_decision, 'get_db', lambda: _DbProxy(db))
    monkeypatch.setattr(attention_decision, 'run_read', _immediate)
    app = FastAPI()
    app.include_router(attention.router)
    app.dependency_overrides[attention.require_user] = lambda: {'id': 'user-1'}
    with TestClient(app) as client:
        response = client.get(f"/api/attention/decisions/{decision['id']}")
    assert response.status_code == 200
    assert response.json() == expected


def test_paused_item_decision_can_be_read(db):
    plan, _source, decision = _raised_decision(db)
    expected = attention._queue_for('user-1', db=db)[0]
    _node_lifecycle(db, plan.id, decision['node_id'], 'pause_node')
    assert attention._queue_for('user-1', db=db) == []
    assert attention_decision.decision_for(decision['id'], 'user-1', db=db) == expected


def test_missing_foreign_answered_and_invalidated_are_indistinguishable(db):
    _plan, _source, decision = _raised_decision(db)
    assert attention_decision.decision_for(decision['id'], 'user-1', db=db) == attention._queue_for('user-1', db=db)[0]
    assert attention_decision.decision_for('unknown', 'user-1', db=db) is None
    assert attention_decision.decision_for(decision['id'], 'other-user', db=db) is None
    decisions.answer(decision['id'], option_id='A', expected_revision=decision['revision'],
                     mutation_id=_mid(), actor=_human(), provenance='test', db=db)
    assert attention_decision.decision_for(decision['id'], 'user-1', db=db) is None
    _plan, _source, withdrawn = _raised_decision(db, title='Withdraw this decision')
    decisions.invalidate(withdrawn['id'], expected_revision=withdrawn['revision'],
                         mutation_id=_mid(), actor=_thread_actor('owner'), provenance='test', db=db)
    assert attention_decision.decision_for(withdrawn['id'], 'user-1', db=db) is None


def test_route_returns_the_queue_row_and_null_for_an_unknown_id(db, monkeypatch):
    _plan, _source, decision = _raised_decision(db)
    monkeypatch.setattr(attention_decision, 'get_db', lambda: _DbProxy(db))
    monkeypatch.setattr(attention_decision, 'run_read', _immediate)
    app = FastAPI()
    app.include_router(attention.router)
    app.dependency_overrides[attention.require_user] = lambda: {'id': 'user-1'}
    with TestClient(app) as client:
        response = client.get(f"/api/attention/decisions/{decision['id']}")
        assert response.status_code == 200
        assert response.json() == attention._queue_for('user-1', db=db)[0]
        assert client.get('/api/attention/decisions/unknown').json() is None


def test_read_statement_count_does_not_grow_with_other_decisions(db):
    _plan, _source, target = _raised_decision(db)
    _raised_decision(db, title='Other 1')

    def count():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            assert attention_decision.decision_for(target['id'], 'user-1', db=db) is not None
        finally:
            db.set_trace_callback(None)
        return len(statements)

    one = count()
    for index in range(2, 201):
        _raised_decision(db, title=f'Other {index}')
    assert count() == one
