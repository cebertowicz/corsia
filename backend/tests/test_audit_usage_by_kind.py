from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from time import monotonic

import pytest

START = "2026-09-20T00:00:00Z"
END = "2026-09-21T00:00:00Z"
PRICED_MODEL = "claude-code/claude-sonnet-5-5"


@pytest.fixture
def usage_audit(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p1','ProjectOne','t','t')")
        db.executemany(
            "INSERT INTO threads(id,user_id,project_id,title,spawned_by,agent_enabled,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?, 't','t')",
            [("caller", "owner", "p1", "TitleA", None, 1),
             ("worker", "owner", "p1", "TitleB", "caller", 0),
             ("chat", "owner", None, "TitleC", None, 0),
             ("archived", "owner", "p1", "TitleD", None, 0),
             ("foreign", "foreign-user", "p1", "TitleE", None, 1)])
        db.execute("UPDATE threads SET lifecycle_state='archived', archived_reason='user' WHERE id='archived'")

    def read(since=START, until=END):
        from api.audit_metric_readers import READERS
        return audit_reads.read_audit_metric("caller", "owner", "usage_by_kind", since=since, until=until,
                                             readers=READERS)

    return isolated_db, read


def add_raw(db, id, thread, source, model=PRICED_MODEL, created="2026-09-20T01:00:00",
            prompt=10, completion=2, cache_creation=0, cache_read=0, manifest=None):
    db.execute(
        "INSERT INTO llm_usage(id,thread_id,model,source,prompt_tokens,completion_tokens,"
        "cache_creation_tokens,cache_read_tokens,total_tokens,created_at,context_manifest_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (id, thread, model, source, prompt, completion, cache_creation, cache_read,
         prompt + completion + cache_creation + cache_read, created, manifest))


def test_usage_by_kind_prices_one_hour_writes_and_reports_them_on_every_call(usage_audit):
    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "split", "caller", "external_harness:claude-code",
                prompt=0, completion=0, cache_creation=1000)
        db.execute("UPDATE llm_usage SET cache_creation_1h_tokens=600 WHERE id='split'")
        add_raw(db, "refused", "caller", "external_harness:claude-code",
                prompt=0, completion=0, cache_creation=1000)
        db.execute("UPDATE llm_usage SET cache_creation_1h_tokens=900, total_tokens=7 WHERE id='refused'")
    rows = read()["rows"]
    assert len(rows) == 1
    assert rows[0]["dollars"] == pytest.approx((400 * 2.5 + 600 * 4) / 1_000_000)
    assert rows[0]["cache_write"] == 2000
    assert rows[0]["unpriced_calls"] == 1
    # Same calls as cache_write: the refused call counts here and in no dollars.
    assert rows[0]["cache_write_1h"] == 1500


def test_one_hour_writes_are_unknown_before_the_split_was_recorded(usage_audit):
    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "before", "caller", "external_harness:claude-code", cache_creation=1000)
    assert [row["cache_write_1h"] for row in read()["rows"]] == [None]
    with sqlite3.connect(path) as db:
        add_raw(db, "first", "caller", "external_harness:claude-code", cache_creation=1000, created=END[:19])
        db.execute("UPDATE llm_usage SET cache_creation_1h_tokens=0 WHERE id='first'")
    # The first split is recorded as this window ends, so the window still holds none.
    assert [row["cache_write_1h"] for row in read()["rows"]] == [None]
    # Once a window reaches a recorded split, none kept for 1 hour is a measured 0.
    later = read(until="2026-09-21T01:00:00Z")["rows"]
    assert [(row["cache_write"], row["cache_write_1h"]) for row in later] == [(2000, 0)]


def test_each_kind_gets_its_rows(usage_audit):
    path, read = usage_audit
    rows = [
        ("k01", "caller", "conversation"),
        ("k02", "worker", "checkpoint"),
        ("k03", "caller", "artifact_review"),
        ("k04", "caller", "host_access_application_review"),
        ("k05", "caller", "host_access_action_review"),
        ("k06", "worker", "conversation"),
        ("k07", "chat", "conversation"),
        ("k08", "caller", "external_harness:claude-code"),
        ("k09", "archived", "conversation"),
        ("k10", "caller", "future_source"),
        ("k11", "foreign", "conversation"),
        ("k12", "caller", "thread_title"),
    ]
    with sqlite3.connect(path) as db:
        for id, thread, source in rows:
            add_raw(db, id, thread, source)
    result = read()
    assert result["scope"] == "caller_user"
    calls = {row["kind"]: row["calls"] for row in result["rows"]}
    # A checkpoint in a worker's thread is a checkpoint, not worker usage.
    assert calls == {
        "checkpoint": 1,
        "chat_naming": 1,
        "document_review": 1,
        "host_access_application_review": 1,
        "host_access_action_review": 1,
        "persistent_agent": 2,
        "temporary_worker": 1,
        "other_chat": 2,
        "other": 1,
    }
    # Checkpoint cost is one kind: no trigger split and no unknown kind exist.
    assert not [kind for kind in calls if kind.startswith("checkpoint_")]


def test_kinds_sum_to_the_total(usage_audit):
    from api.measurement_token_sql import FRESH_TOKEN_SQL
    from core.cost_identity import IdentityResolver
    from core.measurement_pricing import classify_usage_rows, endpoint_listings, grouped_usage_sql
    from model_identity_fixtures import seed_manifest

    path, read = usage_audit
    with sqlite3.connect(path) as db:
        seed_manifest(db, "m1", "claude-code", "claude-sonnet-5-5", "catalog")
        add_raw(db, "s12", "worker", "external_harness:claude-code", model="claude-code/sonnet",
                prompt=7_000, completion=900, manifest="m1")
        add_raw(db, "s01", "caller", "conversation", prompt=100_000, completion=20_000)
        add_raw(db, "s02", "worker", "checkpoint", prompt=50_000, completion=10_000,
                cache_creation=20_000, cache_read=80_000)
        add_raw(db, "s03", "caller", "artifact_review", model="claude-code/mystery-model",
                prompt=40_000, completion=8_000)
        add_raw(db, "s04", "caller", "conversation", model="omlx@managed/model",
                prompt=30_000, completion=6_000)
        add_raw(db, "s05", "chat", "external_harness:codex", prompt=20_000, completion=4_000)
        add_raw(db, "s06", "caller", "host_access_application_review", prompt=15_000, completion=3_000)
        add_raw(db, "s07", "caller", "host_access_action_review", prompt=12_000, completion=2_500)
        add_raw(db, "s08", "caller", "future_source", prompt=9_000, completion=1_000)
        add_raw(db, "s11", "caller", "thread_title", prompt=8_000, completion=1_500)
        add_raw(db, "s09", "foreign", "conversation", prompt=999_000, completion=999_000)
        add_raw(db, "s10", "caller", "conversation", created="2026-09-19T23:00:00",
                prompt=888_000, completion=888_000)
    rows = read()["rows"]

    params = {"from_ts": START[:13], "to_ts": END[:13]}
    input_class = (f"(SUM({FRESH_TOKEN_SQL}) - COALESCE(SUM(u.completion_tokens),0) "
                   "- COALESCE(SUM(u.cache_creation_tokens),0))")
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        totals = db.execute(
            f"SELECT count(*), {input_class}, SUM(u.completion_tokens), "
            "SUM(u.cache_creation_tokens), SUM(u.cache_read_tokens) "
            "FROM llm_usage u JOIN threads t ON t.id=u.thread_id "
            "WHERE t.user_id='owner' AND u.created_at>=:from_ts AND u.created_at<:to_ts",
            params).fetchone()
        # The independent total is priced the way plan cost prices the same raw rows.
        shapes = [dict(row) for row in db.execute(grouped_usage_sql(
            {"thread_id": "u.thread_id"},
            "llm_usage u JOIN threads t ON t.id=u.thread_id "
            "WHERE t.user_id='owner' AND u.created_at>=:from_ts AND u.created_at<:to_ts"), params)]
        resolve = IdentityResolver(db)
        per_row = classify_usage_rows(
            [{**shape, "model": resolve(shape).key} for shape in shapes], endpoint_listings(db))
    expected_dollars = sum(row["dollars"] for row in per_row if row["outcome"] == "priced")
    expected_unpriced = sum(row["records"] for row in per_row
                            if row["outcome"] not in ("priced", "not_api_priced"))

    # Every column over all kinds equals the total over the same raw rows:
    # nothing counted twice, nothing lost.
    assert sum(row["calls"] for row in rows) == totals[0]
    assert sum(row["prompt"] for row in rows) == totals[1]
    assert sum(row["completion"] for row in rows) == totals[2]
    assert sum(row["cache_write"] for row in rows) == totals[3]
    assert sum(row["cache_read"] for row in rows) == totals[4]
    assert sum(row["dollars"] or 0 for row in rows) == pytest.approx(expected_dollars)
    assert sum(row["unpriced_calls"] for row in rows) == expected_unpriced


def test_other_user_never_appears_and_archived_threads_do(usage_audit):
    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "o1", "caller", "conversation")
        add_raw(db, "a1", "archived", "conversation", prompt=1000)
        add_raw(db, "f1", "foreign", "conversation", prompt=777)
    rows = read()["rows"]
    # The foreign thread's usage never appears; the archived thread's does.
    assert sum(row["calls"] for row in rows) == 2
    assert sum(row["prompt"] for row in rows) == 1010


def test_rollup_states_agree_with_raw_rows(usage_audit):
    from api.usage_rollup import refresh_step

    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "r01", "caller", "conversation", created="2026-09-20T01:30:00")
        add_raw(db, "r02", "worker", "checkpoint", created="2026-09-20T01:45:00")
        add_raw(db, "r03", "caller", "artifact_review", created="2026-09-20T02:10:00")
        add_raw(db, "r04", "chat", "conversation", created="2026-09-20T23:50:00")
    raw = read()
    with sqlite3.connect(path) as db:
        while refresh_step(db, datetime(2026, 9, 21, 3)):
            pass
    assert read() == raw
    with sqlite3.connect(path) as db:
        db.execute("UPDATE llm_usage_hourly_state SET built_through='2026-09-20T23'")
        db.execute("INSERT INTO llm_usage_hourly_dirty(hour) VALUES ('2026-09-20T01')")
    assert read() == raw
    with sqlite3.connect(path) as db:
        db.execute("UPDATE llm_usage_hourly_state SET definition='stale'")
    assert read() == raw


def test_dollars_priced_unpriced_and_local(usage_audit):
    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "p1", "caller", "conversation", prompt=50_000, completion=10_000)
        add_raw(db, "p2", "caller", "conversation", model="claude-code/mystery-model",
                prompt=50_000, completion=10_000)
        add_raw(db, "p3", "caller", "conversation", model="omlx@managed/model",
                prompt=50_000, completion=10_000)
        add_raw(db, "p4", "caller", "conversation", model="external@unlisted/model",
                prompt=50_000, completion=10_000)
        add_raw(db, "p5", "worker", "conversation", model="external@unlisted/model")
    rows = {row["kind"]: row for row in read()["rows"]}
    row = rows["persistent_agent"]
    assert row["calls"] == 4
    # The unlisted model and the External endpoint are visible meter gaps; the local model is not.
    assert row["unpriced_calls"] == 2
    assert (rows["temporary_worker"]["dollars"], rows["temporary_worker"]["unpriced_calls"]) == (None, 1)
    assert row["dollars"] is not None and row["dollars"] > 0


def test_document_review_calls_with_cache_tokens_show_dollars(usage_audit):
    path, read = usage_audit
    with sqlite3.connect(path) as db:
        add_raw(db, "d1", "caller", "artifact_review", cache_creation=3_000, cache_read=5_000)
    rows = {row["kind"]: row for row in read()["rows"]}
    row = rows["document_review"]
    assert row["calls"] == 1
    # A review call's cached tokens are admitted, so a priced model prices the call.
    assert row["dollars"] is not None and row["dollars"] > 0
    assert row["unpriced_calls"] == 0


def test_a_call_is_priced_by_the_model_its_turn_ran_not_its_raw_selector(usage_audit):
    from infra.database import get_db
    from model_identity_fixtures import LOCAL_ID, seed_identity_catalog, seed_manifest

    _, read = usage_audit
    db = get_db()
    try:
        seed_identity_catalog(db)
        seed_manifest(db, "m1", "claude-code", "claude-sonnet-5-5", "catalog")
        add_raw(db, "i1", "caller", "external_harness:claude-code", model="claude-code/sonnet",
                prompt=50_000, completion=10_000, manifest="m1")
        add_raw(db, "i2", "worker", "conversation", prompt=50_000, completion=10_000)
        add_raw(db, "i3", "chat", "conversation", model=LOCAL_ID)
        add_raw(db, "i4", "caller", "checkpoint", model="claude-code/opus")
        db.commit()
    finally:
        db.close()
    rows = {row["kind"]: (row["calls"], row["dollars"], row["unpriced_calls"]) for row in read()["rows"]}
    # An alias whose manifest names the model costs what that model's own selector costs.
    assert rows["persistent_agent"] == rows["temporary_worker"]
    assert rows["persistent_agent"][1] > 0 and rows["persistent_agent"][2] == 0
    # A local model recorded under its catalog id is still local: no dollars, not a gap.
    assert rows["other_chat"] == (1, None, 0)
    # An alias nothing resolves has no known version, so it stays a visible gap.
    assert rows["checkpoint"] == (1, None, 1)


def test_empty_window_returns_no_rows_and_over_seven_days_is_refused(usage_audit):
    _, read = usage_audit
    from infra.audit_reads import AuditReadError

    assert read()["rows"] == []
    with pytest.raises(AuditReadError) as error:
        read(since="2026-09-13T00:00:00Z", until="2026-09-21T00:00:00Z")
    assert error.value.category == "invalid_window"


def test_whole_hours_required(usage_audit):
    _, read = usage_audit
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        read(since="2026-09-20T00:30:00Z", until=END)
    assert error.value.category == "invalid_window"
    assert "whole UTC hours" in error.value.detail


def test_missing_reader_refuses(usage_audit):
    from infra import audit_reads
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        audit_reads.read_audit_metric("caller", "owner", "usage_by_kind", since=START, until=END)
    assert error.value.category == "unavailable"


@pytest.mark.asyncio
async def test_tool_registry_passes_reader_and_requests_refresh(usage_audit, monkeypatch):
    from infra import state
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry
    from api import usage_rollup

    path, _ = usage_audit
    calls = []
    monkeypatch.setattr(usage_rollup, "schedule_refresh", lambda: calls.append(True))
    with sqlite3.connect(path) as db:
        add_raw(db, "raw1", "caller", "conversation", created="2026-09-20T00:01:00")
    tool = AuditReadTool()
    assert "usage_by_kind" in tool.parameters["properties"]["metric"]["enum"]
    assert "usage_by_kind" in tool.description
    assert "trigger split is not available" in tool.description
    registry = ToolRegistry()
    registry.register(tool)
    token = state._current_thread_id.set("caller")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "usage_by_kind", "since": START, "until": END}))
    finally:
        state._current_thread_id.reset(token)
    assert calls == [True]
    assert result["scope"] == "caller_user"
    assert next(row for row in result["rows"])["calls"] == 1


@pytest.mark.asyncio
async def test_http_route_passes_reader_and_requests_refresh(usage_audit, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth_fixtures import OWNER_TOKEN, OWNER_USER
    from api.audit_reads import router
    from api import usage_rollup

    path, _ = usage_audit
    calls = []
    monkeypatch.setattr(usage_rollup, "schedule_refresh", lambda: calls.append(True))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE threads SET user_id=? WHERE id='caller'", (OWNER_USER,))
        add_raw(db, "raw1", "caller", "conversation", created="2026-09-20T00:01:00")
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/api/audit/threads/caller/metrics/usage_by_kind",
        params={"since": START, "until": END},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert response.status_code == 200, response.text
    assert calls == [True]
    assert next(row for row in response.json()["rows"])["calls"] == 1


def test_scale_through_real_reader(usage_audit):
    """A week of rollup rows at today's order of size reads inside the deadline."""
    from api.usage_rollup import definition

    path, read = usage_audit
    total = 50_000
    start = datetime(2026, 9, 20)
    with sqlite3.connect(path) as db:
        db.execute("INSERT OR REPLACE INTO llm_usage_hourly_state(id,definition,built_through) "
                   "VALUES (1,?, '2026-09-27T00')", (definition(),))
        db.executemany(
            "INSERT INTO threads(id,user_id,project_id,created_at,updated_at) VALUES (?,'owner','p1','t','t')",
            [(f"scale-{i}",) for i in range(100)],
        )
        db.executemany(
            "INSERT INTO llm_usage_hourly(hour,thread_id,model,source,vendor_account_id,admission,input_tier,"
            "idle_hours,records,prompt_tokens,completion_tokens,cache_creation_tokens,cache_read_tokens,"
            "total_tokens,fresh_tokens,fresh_unknown_records,cost_records,first_at) "
            "VALUES (?,?,?,'test','a','ok','short_bound',0,1,10,2,3,4,19,15,0,0,'t')",
            (((start + timedelta(hours=hour)).isoformat()[:13], f"scale-{i % 100}", "claude-code/claude-sonnet-5-5")
             for hour in range(168) for i in range(hour, total, 168)),
        )
    began = monotonic()
    result = read(until="2026-09-27T00:00:00Z")
    print(f"SCALE {total} usage_by_kind {monotonic() - began:.4f}s")
    assert sum(row["calls"] for row in result["rows"]) == total