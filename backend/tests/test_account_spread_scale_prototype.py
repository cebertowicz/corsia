"""Disposable scale probe for transaction-local account assignment counts."""
import time

import pytest

from connections.account_spread import ASSIGNMENT_QUERY, assignment_counts
from vendor_account_fixtures import accounts  # noqa: F401


@pytest.mark.parametrize('threads,bindings', [(8460, 6645), (84600, 66450)])
def test_assignment_read_at_census_scales(accounts, threads, bindings):
    db, first, second, third = accounts
    db.executemany(
        "INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user','codex/test','t','t')",
        ((f'scale-{i}',) for i in range(threads)),
    )
    ids = [first['id'], second['id'], third['id']]
    db.executemany(
        "INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,'codex',?)",
        ((f'scale-{i}', ids[i % 3]) for i in range(bindings)),
    )
    db.commit()
    plan = [tuple(row) for row in db.execute('EXPLAIN QUERY PLAN ' + ASSIGNMENT_QUERY, ('codex', 'user', 'user'))]
    trace = []
    db.set_trace_callback(trace.append)
    result = assignment_counts('codex', user_id='user', db=db)
    db.set_trace_callback(None)
    samples = []
    for _ in range(20):
        start = time.perf_counter()
        result = assignment_counts('codex', user_id='user', db=db)
        samples.append((time.perf_counter() - start) * 1000)
    print('FIXTURE', threads, bindings, 'PLAN', plan)
    print('QUERY_COUNT', len(trace), 'STATEMENTS', trace)
    print('RAW_MS', samples, 'P95_MS', sorted(samples)[18])
    assert sum(result.values()) == bindings
