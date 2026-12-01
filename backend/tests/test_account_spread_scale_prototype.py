"""Disposable scale probe for the proposed assignment aggregate."""
import statistics
import time

from vendor_account_fixtures import accounts  # noqa: F401


QUERY = """
SELECT t.model, b.provider, b.account_id, COUNT(*) AS assigned
FROM thread_vendor_accounts b CROSS JOIN threads t
WHERE t.id = b.thread_id AND b.provider = 'codex' AND t.user_id = ? AND t.lifecycle_state = 'active'
  AND t.dormant_at IS NULL AND t.archived_at IS NULL AND t.purged_at IS NULL
  AND (COALESCE(t.agent_enabled, 0) = 0 OR t.agent_status = 'active')
GROUP BY t.model, b.provider, b.account_id
"""


def test_proposed_batch_at_ten_times_census(accounts):
    db, first, second, third = accounts
    db.executemany(
        "INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user','codex/test','t','t')",
        ((f'scale-{i}',) for i in range(84600)),
    )
    ids = [first['id'], second['id'], third['id']]
    db.executemany(
        "INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES (?,'codex',?)",
        ((f'scale-{i}', ids[i % 3]) for i in range(66450)),
    )
    db.execute('CREATE INDEX prototype_binding_provider_account ON thread_vendor_accounts(provider, account_id, thread_id)')
    db.execute('CREATE INDEX prototype_thread_occupancy ON threads(id, user_id, lifecycle_state, dormant_at, archived_at, purged_at, agent_enabled, agent_status, model)')
    db.commit()
    plan = [tuple(row) for row in db.execute('EXPLAIN QUERY PLAN ' + QUERY, ('user',))]
    samples = []
    for _ in range(20):
        start = time.perf_counter()
        rows = db.execute(QUERY, ('user',)).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
    print('PLAN', plan)
    print('RAW_MS', samples)
    print('P95_MS', sorted(samples)[18], 'MEDIAN_MS', statistics.median(samples))
    assert sum(row['assigned'] for row in rows) == 66450
