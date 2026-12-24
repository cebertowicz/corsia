"""Cost's cache-write boundary is derived from recorded usage."""
from datetime import datetime, timedelta, timezone

import pytest

from api.measurement_breaks import source_start_instant
from api.measurement_cost import build_cost
from api.measurement_prepared import DDL, PREPARED_OUTCOME_NODES
from core.measurement_scope import resolve_grain
from infra.measurement_starts import source_first_row_sql
from infra.usage_row import PLAN_FIELDS, write_usage_row

MODEL = 'claude-code/claude-sonnet-5-5'
NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)


def record(db, ident, at, *, split=None, model=MODEL, thread='thread'):
    measured = {'prompt_tokens': 100, 'completion_tokens': 10, 'cache_creation_tokens': 100,
                'cache_read_tokens': 0, 'total_tokens': 210, 'cost_usd': None}
    if split is not None:
        measured.update(cache_creation_5m_tokens=100-split, cache_creation_1h_tokens=split)
    write_usage_row(db, usage_id=ident, thread_id=thread, turn_id=None, model=model,
                    measured=measured, ttft_ms=None, binding={key: None for key in PLAN_FIELDS},
                    source='external_harness:claude-code', now_iso=at)


def prepare(db):
    db.execute('CREATE TEMP TABLE measurement_scope_threads (id TEXT PRIMARY KEY, root_id TEXT)')
    db.execute("INSERT INTO measurement_scope_threads VALUES ('thread','thread')")
    db.execute('CREATE TEMP TABLE measurement_outcome_periods (period TEXT PRIMARY KEY, outcomes INTEGER NOT NULL, first_try INTEGER NOT NULL, rejections INTEGER NOT NULL)')
    db.execute(DDL[PREPARED_OUTCOME_NODES])


def cost(db, kind='weeks', zone='UTC', now=NOW, project='all'):
    grain = resolve_grain(kind, zone, now=now, averaged=True)
    return build_cost(db, {'scope_project': project, 'scope_agent': None, 'user_id': 'steve', 'grain': grain})


def test_split_start_uses_partial_index_and_empty_database_has_no_start(isolated_db):
    from infra.database import get_db
    db = get_db()
    try:
        plan = db.execute('EXPLAIN QUERY PLAN ' + source_first_row_sql('cache_write_split')).fetchall()
        assert any('idx_llm_usage_cache_write_split_start' in str(tuple(row)) for row in plan)
        assert source_start_instant(db, 'cache_write_split') is None
        prepare(db)
        record(db, 'old', '2026-12-20T12:00:00Z')
        assert source_start_instant(db, 'cache_write_split') is None
        result = cost(db)
        assert result['marks'] == [] and result['not_compared'] is None
    finally:
        db.close()


@pytest.mark.parametrize(('kind','zone','expected_period','expected_date'), [
    ('weeks', 'UTC', '2026-12-21', '2026-12-23'),
    ('days', 'UTC', '2026-12-23', '2026-12-23'),
    ('days', 'America/Los_Angeles', '2026-12-22', '2026-12-22'),
])
def test_recorded_split_marks_viewer_period_and_date(isolated_db, kind, zone, expected_period, expected_date):
    from infra.database import get_db
    db = get_db()
    try:
        prepare(db)
        record(db, 'before', '2026-12-20T12:00:00Z')
        record(db, 'split', '2026-12-23T01:00:00Z', split=0)
        record(db, 'one-hour', '2026-12-24T12:00:00Z', split=40)
        result = cost(db, kind, zone)
        mark = {'period': expected_period, 'date': expected_date, 'reason': 'calculation changed'}
        assert result['marks'] == [mark]
        assert result['not_compared'] == mark
    finally:
        db.close()


@pytest.mark.parametrize('model,split', [(MODEL, 0), ('omlx@local/qwen', 40)])
def test_no_positive_priced_one_hour_write_means_no_mark(isolated_db, model, split):
    from infra.database import get_db
    db = get_db()
    try:
        prepare(db)
        record(db, 'before', '2026-12-20T12:00:00Z', model=model)
        record(db, 'split', '2026-12-23T12:00:00Z', split=split, model=model)
        assert cost(db)['marks'] == []
    finally:
        db.close()


def test_a_one_hour_write_that_adds_no_dollars_means_no_mark(isolated_db):
    """The only 1-hour write is on a model with no 1-hour rate, so no dollar was priced the new way."""
    from infra.database import get_db
    db = get_db()
    try:
        prepare(db)
        record(db, 'before', '2026-12-20T12:00:00Z')
        record(db, 'split', '2026-12-23T12:00:00Z', split=0)
        record(db, 'unpriced', '2026-12-24T12:00:00Z', split=40, model='claude-code/not-a-listed-model')
        assert cost(db)['marks'] == []
        record(db, 'priced', '2026-12-25T12:00:00Z', split=40)
        assert [mark['date'] for mark in cost(db)['marks']] == ['2026-12-23']
    finally:
        db.close()


@pytest.mark.parametrize(('offset','drawn','compared'), [(-1, True, False), (0, True, False),
    (1, True, True), (3, True, True), (4, True, True), (5, True, True), (7, True, True), (8, False, False)])
def test_weekly_window_edges(isolated_db, offset, drawn, compared):
    from infra.database import get_db
    db = get_db()
    try:
        prepare(db)
        grain = resolve_grain('weeks', 'UTC', now=NOW, averaged=True)
        first = datetime.fromisoformat(grain.previous.first).replace(tzinfo=timezone.utc)
        boundary = first + timedelta(weeks=offset)
        before = first - timedelta(weeks=2)
        record(db, 'before', before.isoformat())
        record(db, 'split', boundary.isoformat(), split=40)
        result = cost(db)
        assert bool(result['marks']) is drawn
        assert bool(result['not_compared']) is compared
    finally:
        db.close()


def test_project_scope_excludes_other_project_usage(isolated_db):
    from infra.database import get_db
    from api.measurement_queries import prepare_scope_threads
    from test_measurement_agents import _seed_project, _seed_agent
    db = get_db()
    try:
        prepare(db)
        for project, thread in (('p1', 'one'), ('p2', 'two')):
            _seed_project(db, project)
            _seed_agent(db, thread, project_id=project)
        record(db, 'before', '2026-12-20T12:00:00Z', thread='one')
        record(db, 'split', '2026-12-23T12:00:00Z', split=40, thread='two')
        grain = resolve_grain('weeks', 'UTC', now=NOW, averaged=True)
        params = {'scope_project': 'p1', 'scope_agent': None, 'user_id': 'steve', 'grain': grain}
        prepare_scope_threads(db, params)
        assert cost(db, project='p1')['marks'] == []
        record(db, 'own-split', '2026-12-24T12:00:00Z', split=40, thread='one')
        assert cost(db, project='p1')['marks'][0]['date'] == '2026-12-23'
    finally:
        db.close()


def test_where_to_look_drops_only_cost_measures_during_break():
    from test_measurement_where_to_look import _agent, _build, _cell, _cost, _model, _windows
    from api.measurement_agent_cost import DOLLARS_PER_HOUR
    rows = [_agent('a', 'Alpha', **{DOLLARS_PER_HOUR: (1.0, 30, 2.0, 30),
                                    'first_try_acceptance': (0.9, 30, 0.6, 30)})]
    models = {'size_overall': [{'size': 'S', 'cost_per_task': 2.0}],
              'rows': [_model('Model', _cell('S', 30, 1.0, 2.0))]}
    windows = _windows('asks_per_outcome', 0.1, 0.3)
    baseline = _build(*rows, windows=windows, models=models, cost=_cost(1.0, 2.0))
    mark = {'period': '2026-10-26', 'date': '2026-10-28', 'reason': 'calculation changed'}
    held = _build(*rows, windows=windows, models=models, cost={**_cost(1.0, 2.0), 'not_compared': mark})
    assert baseline['not_compared'] is None and held['not_compared'] == mark
    assert _build(*rows, windows=windows, models=models)['not_compared'] is None
    all_rows = lambda result: result['worse'] + result['improved']
    forbidden = {'cost_per_hour', 'dollars_per_hour', 'cost_per_task'}
    assert forbidden <= {row['measure'] for row in all_rows(baseline)}
    assert not forbidden & {row['measure'] for row in all_rows(held)}
    assert {row['measure'] for row in all_rows(held)} == {'asks_per_outcome', 'first_try_acceptance'}


def test_migration_is_idempotent(isolated_db):
    from infra.database import get_db
    from infra.migration_231_to_232_one_hour_writes import migrate_231_to_232
    db = get_db()
    try:
        migrate_231_to_232(db)
        migrate_231_to_232(db)
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE name='idx_llm_usage_cache_write_split_start'").fetchone()[0] == 1
    finally:
        db.close()
