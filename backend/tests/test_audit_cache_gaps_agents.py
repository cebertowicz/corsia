"""cache_gaps' two per-agent counts: earn-back bands, and the next call after an idle checkpoint."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.test_audit_cache_gaps import (  # noqa: F401  (fixtures and helpers)
    MODEL, _call, _connect, _row, cache_audit,
)

NONE = {"agents": 0, "W0": 0}


def _idle(db, thread, installed_at, *, trigger="idle", harness="claude-code"):
    """An installed checkpoint of ``trigger`` on ``thread``, through the writers."""
    from core.checkpoint_types import CheckpointRequest
    from infra.checkpoints import capture, create_running, install

    name = f"cp-{thread}"
    create_running(CheckpointRequest(
        id=name, thread_id=thread, history_epoch=0, previous_generation_id=None,
        through_seq=3, through_message_id=f"{thread}-m3", trigger=trigger, mode="warm",
        source_harness=harness, source_model=MODEL, writer_harness=harness,
        writer_model=MODEL, originating_turn_id="turn-1", first_included_seq=1,
        started_at=installed_at), db=db)
    capture(name, raw_result="summary", usage_json='{"input_tokens":1}',
            captured_at=installed_at, db=db)
    install(name, installed_at=installed_at, db=db)


def _agent(db, thread, *, new_tokens):
    """Two calls 30 minutes apart: P is 9,000 and W0 is ``new_tokens``.

    The second call reads its whole 9,000-token prefix, so all it writes is new.
    """
    _call(db, f"{thread}-1", thread, "2026-09-20T02:00:00", prompt=9000, write=0, read=0)
    _call(db, f"{thread}-2", thread, "2026-09-20T02:30:00", prompt=0, write=new_tokens, read=9000)


def test_agents_of_one_kind_are_sorted_by_what_the_hour_earned_back(cache_audit):
    """The hour saves at most 1.225 x 9,000 = 11,025 for each agent.

    Its extra cost is 0.75 x W0, so it breaks even at W0 = 14,700 and earns back half
    at 29,400. Each edge belongs to the band above it.
    """
    path, read = cache_audit
    with _connect(path) as db:
        for thread, new_tokens in (("caller", 14_000), ("wt", 15_000), ("pz", 29_000),
                                   ("bnd", 30_000), ("worker", 90_000)):
            _agent(db, thread, new_tokens=new_tokens)
    rows = read()["rows"]
    top = _row(rows, "top_level_agent")
    assert top["hour_earns_back"] == {
        "100_pct_or_more": {"agents": 1, "W0": 14_000},
        "50_to_100_pct": {"agents": 2, "W0": 44_000},
        "under_50_pct": {"agents": 1, "W0": 30_000},
    }
    assert sum(band["W0"] for band in top["hour_earns_back"].values()) == top["target"]["W0"]
    assert _row(rows, "worker")["hour_earns_back"] == {
        "100_pct_or_more": NONE, "50_to_100_pct": NONE,
        "under_50_pct": {"agents": 1, "W0": 90_000},
    }
    for kind in ("access_review", "checkpoint_side"):
        assert "hour_earns_back" not in _row(rows, kind)


def test_an_agent_that_wrote_and_paused_for_nothing_is_in_no_band(cache_audit):
    path, read = cache_audit
    with _connect(path) as db:
        _call(db, "u-1", "caller", "2026-09-20T02:00:00", prompt=100, write=0, read=0)
    bands = _row(read()["rows"], "top_level_agent")["hour_earns_back"]
    assert bands == {"100_pct_or_more": NONE, "50_to_100_pct": NONE, "under_50_pct": NONE}


def _next(result):
    rows = result["rows"]
    assert all("next_call_after_idle_checkpoint" not in row for row in rows
               if row["kind"] != "top_level_agent")
    return _row(rows, "top_level_agent")["next_call_after_idle_checkpoint"]


def test_idle_checkpoints_by_the_time_to_the_agents_next_own_call(cache_audit):
    path, read = cache_audit
    with _connect(path) as db:
        for thread in ("caller", "wt", "pz", "bnd", "excl"):
            _idle(db, thread, "2026-09-20T03:00:00")
        # The checkpoint's own call is recorded on the agent's thread and is not a wake.
        _call(db, "u-own", "caller", "2026-09-20T03:00:01", prompt=1, write=0, read=0,
              source="checkpoint", turn=None)
        _call(db, "u-soon", "caller", "2026-09-20T03:04:00", prompt=1, write=0, read=0)
        _call(db, "u-five", "wt", "2026-09-20T03:05:01", prompt=1, write=0, read=0)
        _call(db, "u-hour", "pz", "2026-09-20T03:59:00", prompt=1, write=0, read=0)
        _call(db, "u-late", "bnd", "2026-09-20T04:01:00", prompt=1, write=0, read=0)
        # excl is never called again. A call before the checkpoint is not the next one.
        _call(db, "u-before", "excl", "2026-09-20T02:59:00", prompt=1, write=0, read=0)
    assert _next(read()) == {"under_5_min": 1, "5_to_60_min": 2, "over_60_min": 2}


def test_only_idle_checkpoints_of_the_users_claude_code_agents_count(cache_audit):
    path, read = cache_audit
    with _connect(path) as db:
        _idle(db, "caller", "2026-09-20T03:00:00", trigger="pressure")
        _idle(db, "wt", "2026-09-20T03:00:00", harness="codex")
        _idle(db, "worker", "2026-09-20T03:00:00")
        _idle(db, "chat", "2026-09-20T03:00:00")
        _idle(db, "foreign", "2026-09-20T03:00:00")
    assert _next(read()) == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 0}


@pytest.mark.parametrize("measured", [True, False])
def test_a_turn_recorded_only_as_a_whole_is_a_next_call(cache_audit, measured):
    """It shows the agent was called, so its bin can't depend on whether its totals were known."""
    from infra.turn_usage_receipts import _receipt_id

    path, read = cache_audit
    whole = _receipt_id("turn-w", "terminal")
    with _connect(path) as db:
        _idle(db, "caller", "2026-09-20T03:00:00")
        _call(db, whole, "caller", "2026-09-20T03:02:00", prompt=1, write=0, read=0, turn="turn-w")
        if not measured:
            db.execute("UPDATE llm_usage SET prompt_tokens=NULL,completion_tokens=NULL,total_tokens=NULL,"
                       "cache_creation_tokens=NULL,cache_read_tokens=NULL WHERE id=?", (whole,))
    result = read()
    assert _next(result) == {"under_5_min": 1, "5_to_60_min": 0, "over_60_min": 0}
    # It is still no call of its own in the gaps.
    top = _row(result["rows"], "top_level_agent")
    assert sum(top["calls"].values()) == 0 and top["whole_turn_rows"] == int(measured)


def test_back_to_back_windows_count_each_idle_checkpoint_once(cache_audit):
    """Each is counted an hour after its install, whichever window its next call is in."""
    path, read = cache_audit
    cut = "2026-09-20T12:00:00Z"
    with _connect(path) as db:
        for thread, at in (("caller", "2026-09-20T10:59:59"), ("wt", "2026-09-20T11:00:00"),
                           ("pz", "2026-09-20T11:58:00")):
            _idle(db, thread, at)
        _call(db, "u-1", "caller", "2026-09-20T11:30:00", prompt=1, write=0, read=0)
        _call(db, "u-2", "wt", "2026-09-20T12:10:00", prompt=1, write=0, read=0)
        _call(db, "u-3", "pz", "2026-09-20T12:01:00", prompt=1, write=0, read=0)
    first, second, whole = _next(read(until=cut)), _next(read(since=cut)), _next(read())
    assert first == {"under_5_min": 0, "5_to_60_min": 1, "over_60_min": 0}
    assert second == {"under_5_min": 1, "5_to_60_min": 0, "over_60_min": 1}
    assert whole == {name: first[name] + second[name] for name in whole}


def test_a_checkpoint_still_inside_its_hour_is_not_counted_yet(cache_audit):
    """A window that runs to now, or past it, never reads a fresh checkpoint as never called."""
    path, read = cache_audit
    now = datetime.now(UTC).replace(tzinfo=None)
    with _connect(path) as db:
        _idle(db, "wt", (now - timedelta(minutes=90)).isoformat())
        _idle(db, "caller", (now - timedelta(minutes=30)).isoformat())
    result = read(since=(now - timedelta(hours=6)).isoformat() + "Z",
                  until=(now + timedelta(hours=2)).isoformat() + "Z")
    assert _next(result) == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 1}


def test_no_thread_leaves_the_read(cache_audit):
    path, read = cache_audit
    with _connect(path) as db:
        _agent(db, "caller", new_tokens=14_000)
        _idle(db, "caller", "2026-09-20T03:00:00")
    flat = json.dumps(read()["rows"])
    assert "caller" not in flat and "thread" not in flat


def test_the_idle_read_opens_each_checkpoint_and_next_call_by_key(cache_audit):
    """No scan of ``checkpoints`` or the ledger: the window's installs drive both lookups."""
    from api.audit_cache_gaps import _CANDIDATE_SOURCES
    from api.audit_cache_gaps_agents import _NEXT_CALL_SQL

    path, _read = cache_audit
    params = {"user_id": "owner", "lookback": "2026-09-19T23:00:00", "until": "2026-09-21T00:00:00",
              "counted_until": "2026-09-20T23:00:00", "hour": "+3600.0 seconds", **_CANDIDATE_SOURCES}
    with _connect(path) as db:
        plan = [str(row[-1]) for row in db.execute("EXPLAIN QUERY PLAN " + _NEXT_CALL_SQL, params)]
    joined = "\n".join(plan)
    assert "SEARCH s USING INDEX checkpoint_sizes_installed (installed_at>? AND installed_at<?)" in plan, joined
    assert "SEARCH c USING INTEGER PRIMARY KEY (rowid=?)" in plan, joined
    assert any(line.startswith("SEARCH u USING INDEX idx_llm_usage_thread "
                               "(thread_id=? AND created_at>? AND created_at<?)") for line in plan), joined


@pytest.mark.parametrize("field", ["hour_earns_back", "next_call_after_idle_checkpoint"])
def test_the_new_fields_are_defined_with_the_answer_and_not_in_the_tool_text(field):
    from tools.audit_reads import _CACHE_GAPS_HOW_TO_READ, AuditReadTool

    assert field in _CACHE_GAPS_HOW_TO_READ
    assert field not in AuditReadTool().description
