"""The 1-hour part of Claude's cache writes prices at its own rate, everywhere.

Unit prices from ``llm.api_equivalent``, the raise a grouped source that leaves
the count out must hit in ``classify_usage_rows``, and the same calls costing the
same dollars through the ledger grouping, the per-task stored summary and the
hourly summary Measurement reads.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.measurement_pricing import classify_usage_rows, endpoint_listings, grouped_usage_sql
from llm.api_equivalent import api_equivalent, has_unpublished_cache_rate
from llm.list_prices import LIST_PRICES

# claude-opus-5-5's list rates per million tokens, as literals so these tests
# never ask the code under test for its own answer.
INPUT, OUTPUT, WRITE_5M, WRITE_1H = 4, 20, 5, 8
CLAUDE = "claude-code/claude-opus-5-5"


def _shape(**overrides):
    """One grouped ledger shape, as ``grouped_usage_sql`` and the stored reads yield it."""
    row = {"model": CLAUDE, "admission": "ok", "input_tier": "short_bound", "idle_hours": 0,
           "records": 1, "prompt_tokens": 1000, "completion_tokens": 100,
           "cache_creation_tokens": 1000, "cache_read_tokens": 0, "cache_creation_1h_tokens": 0}
    return {**row, **overrides}


def test_every_claude_entry_lists_a_one_hour_rate_at_twice_its_base_input():
    claude = [price for price in LIST_PRICES if price.model.startswith("claude-")]
    assert len(claude) == 12
    for price in claude:
        assert price.one_hour_cache_write_per_million == 2 * price.input_per_million, price.model
    haiku = next(price for price in claude if price.model == "claude-haiku-5-5")
    assert haiku.long_one_hour_cache_write_per_million == 2 * haiku.long_input_per_million


def test_no_other_provider_lists_a_one_hour_rate():
    assert all(price.one_hour_cache_write_per_million is None
               and price.long_one_hour_cache_write_per_million is None
               for price in LIST_PRICES if not price.model.startswith("claude-"))


def test_a_mixed_write_prices_each_part_at_its_own_rate():
    assert api_equivalent(CLAUDE, 1000, 100, 1000, 0, one_hour_cache_write=600) == pytest.approx(
        (1000 * INPUT + 100 * OUTPUT + 400 * WRITE_5M + 600 * WRITE_1H) / 1_000_000)


def test_no_one_hour_count_prices_every_write_at_the_five_minute_rate():
    plain = api_equivalent(CLAUDE, 1000, 100, 1000, 0)
    assert plain == pytest.approx((1000 * INPUT + 100 * OUTPUT + 1000 * WRITE_5M) / 1_000_000)
    assert api_equivalent(CLAUDE, 1000, 100, 1000, 0, one_hour_cache_write=0) == plain


def test_a_positive_one_hour_count_without_a_published_rate_is_unknown():
    model = "codex/gpt-6.1-terra"  # a published write rate, no 1-hour rate
    assert api_equivalent(model, 0, 0, 100, 0, one_hour_cache_write=100) is None
    assert has_unpublished_cache_rate(model, 100, 0, one_hour_cache_write=100)
    assert not has_unpublished_cache_rate(model, 100, 0)


def test_a_one_hour_count_above_the_write_total_is_unknown():
    assert api_equivalent(CLAUDE, 0, 0, 100, 0, one_hour_cache_write=101) is None


def test_a_grouped_source_without_the_count_raises():
    row = _shape()
    del row["cache_creation_1h_tokens"]
    with pytest.raises(KeyError):
        classify_usage_rows([row], {})


def test_classify_treats_null_count_as_zero():
    row = classify_usage_rows([_shape(cache_creation_1h_tokens=None)], {})[0]
    assert row["outcome"] == "priced"
    assert row["dollars"] == pytest.approx((1000 * INPUT + 100 * OUTPUT + 1000 * WRITE_5M) / 1_000_000)


def test_classify_prices_the_one_hour_part():
    priced = classify_usage_rows([_shape(cache_creation_1h_tokens=600)], {})[0]
    assert priced["outcome"] == "priced"
    assert priced["dollars"] == pytest.approx(
        (1000 * INPUT + 100 * OUTPUT + 400 * WRITE_5M + 600 * WRITE_1H) / 1_000_000)


def test_the_same_calls_cost_the_same_through_every_summary(isolated_db):
    from api.measurement_cost import build_cost
    from api.usage_rollup import refresh_step
    from core import node_usage_groups
    from core.cost_identity import IdentityResolver
    from infra.database import get_db
    from plans import node_cost, service
    from tests.test_measurement_cost import PARAMS, _seed

    now = datetime(2026, 9, 29, 12, tzinfo=timezone.utc)
    db = get_db()
    try:
        _seed(db, [])
        db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) "
                   "VALUES ('thread','steve','t','t','t')")
        plan = service.ensure_plan("thread", "thread", db=db)
        node = service.add_node(plan.id, kind="task", title="Task", acceptance_criteria="d", db=db)
        for usage_id, split, at in (("u-split", (400, 600), "2026-09-22T09:15:00Z"),
                                    ("u-plain", None, "2026-09-24T17:05:00Z")):
            five, one = split if split else (None, None)
            db.execute(
                "INSERT INTO llm_usage (id,thread_id,turn_id,model,prompt_tokens,completion_tokens,"
                "cache_creation_tokens,cache_read_tokens,total_tokens,cost_usd,source,created_at,"
                "plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role,"
                "cache_creation_5m_tokens,cache_creation_1h_tokens) "
                "VALUES (?,'thread','t',?,1000,100,1000,0,2100,0.01,'external_harness:claude-code',?,?,?,?,?,'execution',?,?)",
                (usage_id, CLAUDE, at, plan.id, node.id, f"attempt-{usage_id}", node.commitment_id, five, one))
        db.execute(
            "INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,cache_creation_tokens,"
            "cache_read_tokens,total_tokens,source,created_at,plan_id,plan_node_id,plan_attempt_id,"
            "plan_commitment_id,plan_usage_role,cache_creation_1h_tokens) "
            "VALUES ('refused','thread',?,1000,100,1000,0,7,'external_harness:claude-code',"
            "'2026-09-24T17:05:00Z',?,?,?,?,'execution',900)",
            (CLAUDE, plan.id, node.id, 'attempt-refused', node.commitment_id))
        db.commit()
        node_usage_groups.ensure(db)
        assert node_usage_groups.ready(db)
        while refresh_step(db, now):
            pass

        rows = [dict(row) for row in db.execute(
            grouped_usage_sql({"node": "u.plan_node_id"}, "llm_usage u WHERE u.plan_node_id=?"), (node.id,))]
        resolve = IdentityResolver(db)
        for row in rows:
            row["model"] = resolve(row).key
        ledger = sum(row["dollars"] for row in classify_usage_rows(rows, endpoint_listings(db))
                     if row["outcome"] == "priced")
        per_task = node_cost.project_many([plan.id], db=db, now=now)[plan.id][node.id]["own"]["model_cost_usd"]
        hourly = build_cost(db, PARAMS)

        want = ((1000 * INPUT + 100 * OUTPUT + 400 * WRITE_5M + 600 * WRITE_1H)
                + (1000 * INPUT + 100 * OUTPUT + 1000 * WRITE_5M)) / 1_000_000
        assert ledger == pytest.approx(want)
        assert per_task["known"] == pytest.approx(want)
        assert per_task["unknown_rows"] == 1
        # Measurement serves dollars rounded to 1e-10; the groupings sum unrounded prices.
        assert hourly["latest"]["dollars"] == pytest.approx(want, abs=1e-9)
        # Node groups keep admitted counts; the hourly cache groups raw counts by admission.
        assert db.execute("SELECT SUM(cache_creation_1h_tokens) FROM llm_usage_node_groups").fetchone()[0] == 600
        assert db.execute("SELECT SUM(cache_creation_1h_tokens) FROM llm_usage_hourly").fetchone()[0] == 1500
    finally:
        db.close()