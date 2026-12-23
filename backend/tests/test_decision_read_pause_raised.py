"""One decision read by id: it reads back what the Needs-you queue would carry,
and still reads back when the queue leaves it out for a paused plan or item."""

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import attention, attention_decision
from plans import closure, decisions, service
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


def _archive_project(db, plan, source, decision):
    db.execute(
        "INSERT OR IGNORE INTO projects (id,name,status,created_at,updated_at)"
        " VALUES ('project-1','Project 1','active','t','t')"
    )
    archived = db.execute("UPDATE projects SET status='archived' WHERE id='project-1'")
    assert archived.rowcount == 1


def _archive_owner(db, plan, source, decision):
    db.execute("UPDATE threads SET archived_at='t', lifecycle_state='archived' WHERE id='owner'")


def _close_source(db, plan, source, decision):
    closure.close_node(source.id, reason='Not needed', actor_id='owner', provenance='test', db=db)


_SITUATIONS = {
    'raised': (lambda db, plan, source, decision: None, 'user-1'),
    'plan paused': (lambda db, plan, source, decision: _lifecycle(db, plan.id, 'pause'), 'user-1'),
    'item paused': (
        lambda db, plan, source, decision: _node_lifecycle(db, plan.id, decision['node_id'], 'pause_node'),
        'user-1',
    ),
    'project archived': (_archive_project, 'user-1'),
    'owner thread archived': (_archive_owner, 'user-1'),
    'source task closed': (_close_source, 'user-1'),
    'another person': (lambda db, plan, source, decision: None, 'user-2'),
}


@pytest.mark.parametrize('situation', sorted(_SITUATIONS))
def test_a_decision_reads_exactly_when_this_person_may_answer_it(db, situation):
    """One gate for both: the read is never wider or narrower than the answer."""
    arrange, user_id = _SITUATIONS[situation]
    plan, source, decision = _raised_decision(db)
    arrange(db, plan, source, decision)
    db.commit()
    read = attention_decision.decision_for(decision['id'], user_id, db=db)
    try:
        decisions.answer(decision['id'], option_id='A', expected_revision=decision['revision'],
                         mutation_id=_mid(), actor=_human(user_id), provenance='test', db=db)
        answered = True
    except (PermissionError, service.PlanError):
        answered = False
    assert (read is not None) == answered
    assert answered == (situation in ('raised', 'plan paused', 'item paused', 'project archived'))


def _read_cost(db, decision_id: str) -> tuple[int, int]:
    """Statements and SQLite VM steps (in hundreds) one read runs."""
    statements, steps = [], [0]

    def tick():
        steps[0] += 1
        return 0

    db.set_trace_callback(statements.append)
    db.set_progress_handler(tick, 100)
    try:
        assert attention_decision.decision_for(decision_id, 'user-1', db=db) is not None
    finally:
        db.set_trace_callback(None)
        db.set_progress_handler(None, 0)
    return len(statements), steps[0]


def test_read_cost_does_not_grow_with_other_decisions_or_the_persons_other_chats(db):
    """Access check included: the read is bounded by the one decision it names."""
    _plan, _source, target = _raised_decision(db)
    _raised_decision(db, title='Other 1')
    statements, steps = _read_cost(db, target['id'])
    for index in range(2, 201):
        _raised_decision(db, title=f'Other {index}')
    for index in range(300):
        db.execute(
            """INSERT INTO threads
               (id,user_id,project_id,spawned_by,lifecycle_state,archived_at,
                title,model,created_at,updated_at)
               VALUES (?,'user-1','project-1',NULL,'active',NULL,?,'claude-code/sonnet','t','t')""",
            (f'chat-{index}', f'chat {index}'),
        )
        service.ensure_plan('thread', f'chat-{index}', db=db)
    db.commit()
    grown_statements, grown_steps = _read_cost(db, target['id'])
    assert grown_statements == statements
    # Index depth may add a step or two per lookup; a scan of 300 chats or 200 decisions adds hundreds.
    assert grown_steps <= steps + 2
