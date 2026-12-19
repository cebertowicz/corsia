from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime

import pytest


def _seed(path) -> None:
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
            [("p1", "Shared", "t", "t"), ("p2", "Other", "t", "t")],
        )
        db.executemany(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("steve-p1", "steve", "p1", "A", "t", "t"),
                ("leksi-p1", "leksi", "p1", "B", "t", "t"),
                ("steve-p2", "steve", "p2", "C", "t", "t"),
            ],
        )
        db.executemany(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("m1", "steve-p1", "user", "caller message", "t", 1),
                ("m2", "leksi-p1", "user", "FOREIGN SECRET" * 100, "t", 1),
                ("m3", "steve-p2", "user", "OTHER PROJECT" * 100, "t", 1),
            ],
        )
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES (?,?,0,0,'origin','idle','cold','installed',"
            "'x','x','x','x',0,'[]','t')",
            [("seed-c1", "steve-p1"), ("seed-c2", "leksi-p1"),
             ("seed-c3", "steve-p2")],
        )


def test_stored_message_pressure_only_returns_caller_user_and_project(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    result = audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")
    assert result["scope"] == "caller_user_and_project"
    assert [row["thread_id"] for row in result["rows"]] == ["steve-p1"]
    assert "caller message" not in json.dumps(result)
    assert "FOREIGN SECRET" not in json.dumps(result)

    with pytest.raises(audit_reads.AuditReadError, match="caller-owned") as wrong_user:
        audit_reads.read_audit_metric("steve-p1", "leksi", "stored_message_pressure")
    assert wrong_user.value.category == "scope_denied"
    assert audit_reads.read_audit_metric("steve-p2", "steve", "stored_message_pressure")["rows"][0]["thread_id"] == "steve-p2"


def test_no_checkpoint_is_labeled_as_stored_history(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES ('uncheckpointed','steve','p1','D','t','t')"
        )
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('uncheckpointed-msg','uncheckpointed','user',?, 't',1)",
            ("huge uncheckpointed message" * 500,),
        )
    rows = audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")["rows"]
    assert [row["thread_id"] for row in rows] == ["uncheckpointed", "steve-p1"]
    assert rows[0]["checkpoint_state"] == "no_checkpoint"
    assert rows[0]["stored_messages"] == 1
    assert rows[1]["checkpoint_state"] == "installed"


def test_pressure_ranking_discloses_top_ten_limit(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES (?,'steve','p1','T','t','t')",
            [(f"rank-{i}",) for i in range(11)],
        )
        db.executemany(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES (?,?,'user',?,'t',1)",
            [(f"rank-msg-{i}", f"rank-{i}", "x" * (100 + i * 4))
             for i in range(11)],
        )
    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "stored_message_pressure"
    )
    assert result["rank_limit"] == 10
    assert [row["thread_id"] for row in result["rows"]] == [
        f"rank-{i}" for i in range(10, 0, -1)
    ]


def test_pressure_activity_window_is_explicit_subset(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "UPDATE threads SET updated_at='2026-09-22T12:00:00+00:00' "
            "WHERE id='steve-p1'"
        )
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES ('older','steve','p1','Old','t','2026-09-21T12:00:00+00:00')"
        )
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('older-msg','older','user',?, 't',1)", ("old" * 1000,)
        )
    global_rows = audit_reads.read_audit_metric(
        "steve-p1", "steve", "stored_message_pressure"
    )["rows"]
    assert [row["thread_id"] for row in global_rows] == ["older", "steve-p1"]
    recent = audit_reads.read_audit_metric(
        "steve-p1", "steve", "stored_message_pressure",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )
    assert recent["window"] == [
        "2026-09-22T00:00:00+00:00", "2026-09-23T00:00:00+00:00"
    ]
    assert [row["thread_id"] for row in recent["rows"]] == ["steve-p1"]
    with pytest.raises(audit_reads.AuditReadError) as half_window:
        audit_reads.read_audit_metric(
            "steve-p1", "steve", "stored_message_pressure",
            since="2026-09-22T00:00:00Z",
        )
    assert half_window.value.category == "invalid_window"


@pytest.mark.parametrize("state,reason", [("purged", None), ("archived", "user")])
def test_unavailable_actor_is_denied(isolated_db, monkeypatch, state, reason):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "UPDATE threads SET lifecycle_state=?, archived_reason=? WHERE id='steve-p1'",
            (state, reason),
        )
    for metric in audit_reads.AUDIT_METRICS:
        with pytest.raises(audit_reads.AuditReadError) as denied:
            audit_reads.read_audit_metric(
                "steve-p1", "steve", metric,
                **({} if metric == "stored_message_pressure" else {
                    "since": "2026-09-22T00:00:00Z", "until": "2026-09-23T00:00:00Z"
                }),
            )
        assert denied.value.category == "scope_denied"


def test_stored_message_pressure_uses_available_threads_and_current_epoch(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute("UPDATE threads SET history_epoch=1 WHERE id='steve-p1'")
        db.execute("UPDATE messages SET seq=2 WHERE id='m1'")
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('m4','steve-p1','user','new tail','t',3)"
        )
        db.executemany(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at,"
            "lifecycle_state,archived_reason) VALUES (?,'steve','p1','A','t','t','archived',?)",
            [("steve-user-archive", "user"), ("steve-dormant", "dormancy")],
        )
        db.executemany(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES (?,?, 'user', ?, 't', 1)",
            [
                ("archived-msg", "steve-user-archive", "archived" * 100),
                ("dormant-msg", "steve-dormant", "dormant" * 100),
            ],
        )
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES (?,'steve-p1',?,?, 'm1','idle','cold','installed',"
            "'x','x','x','x',0,'[]','2026-09-22T01:00:00+00:00')",
            [("old-epoch", 0, 100), ("current-epoch", 1, 2)],
        )
        db.execute(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES ('dormant-c','steve-dormant',0,0,'origin','idle','cold',"
            "'installed','x','x','x','x',0,'[]','t')"
        )
    rows = audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")["rows"]
    assert [row["thread_id"] for row in rows] == ["steve-dormant", "steve-p1"]
    assert rows[1]["stored_messages"] == 1


def test_metric_window_and_output_caps(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    empty = audit_reads.read_audit_metric(
        "steve-p1", "steve", "lease_reviews",
        since="2026-09-01T00:00:00Z", until="2026-09-02T00:00:00Z",
    )
    assert empty["rows"] == []
    assert empty["scope"] == "caller_user_and_project"
    with pytest.raises(audit_reads.AuditReadError) as long_window:
        audit_reads.read_audit_metric(
            "steve-p1", "steve", "checkpoint_health",
            since="2026-09-01T00:00:00Z", until="2026-09-09T00:00:00Z",
        )
    assert long_window.value.category == "invalid_window"
    with pytest.raises(audit_reads.AuditReadError) as unexpected_window:
        audit_reads.read_audit_metric(
            "steve-p1", "steve", "stored_message_pressure",
            since="2026-09-01T00:00:00Z",
        )
    assert unexpected_window.value.category == "invalid_window"
    monkeypatch.setattr(audit_reads, "MAX_BYTES", 10)
    with pytest.raises(audit_reads.AuditReadError) as too_large:
        audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")
    assert too_large.value.category == "result_limit"


@pytest.mark.asyncio
async def test_agent_tool_uses_injected_thread_identity(isolated_db, monkeypatch):
    from infra import audit_reads
    from tools.audit_reads import AuditReadTool

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    result = json.loads(await AuditReadTool().execute(
        metric="stored_message_pressure", _thread_id="steve-p1", _thread_project_id="p2"
    ))
    assert [row["thread_id"] for row in result["rows"]] == ["steve-p1"]
    denied = json.loads(await AuditReadTool().execute(metric="stored_message_pressure"))
    assert denied["error"] == "scope_denied"


@pytest.mark.asyncio
async def test_real_tool_registry_ignores_forged_scope(isolated_db, monkeypatch):
    from infra import audit_reads, state
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    registry = ToolRegistry()
    registry.register(AuditReadTool())
    thread_token = state._current_thread_id.set("steve-p1")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "stored_message_pressure", "_thread_id": "leksi-p1"}
        ))
    finally:
        state._current_thread_id.reset(thread_token)
    assert [row["thread_id"] for row in result["rows"]] == ["steve-p1"]


def test_checkpoint_health_counts_only_owned_rows(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at,"
            "lifecycle_state,archived_reason) VALUES "
            "('archived-health','steve','p1','A','t','t','archived','user')"
        )
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES (?,?,0,1,'m','idle','cold',?,'x','x','x','x',0,'[]',?)",
            [
                ("hidden-health", "archived-health", "failed", "2026-09-22T01:00:00+00:00"),
                ("c1", "steve-p1", "failed", "2026-09-22T01:00:00+00:00"),
                ("c2", "leksi-p1", "failed", "2026-09-22T01:00:00+00:00"),
                ("c3", "steve-p2", "failed", "2026-09-22T01:00:00+00:00"),
                ("c4", "steve-p1", "installed", "2026-09-22T02:00:00+00:00"),
            ],
        )
    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "checkpoint_health",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )
    assert result["rows"] == [
        {"trigger": "idle", "status": "failed", "mode": "cold", "n": 1,
         "recovered": 1, "unrecovered": 0},
        {"trigger": "idle", "status": "installed", "mode": "cold", "n": 1,
         "recovered": 0, "unrecovered": 0, "zero_entry": 1, "limit_refusal": 0},
    ]


def test_checkpoint_health_unrecovered_failure_has_zero_recovered(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES ('failed-no-install', 'steve-p1', 0, 1, 'm', 'idle', 'cold', "
            "'failed', 'x', 'x', 'x', 'x', 0, '[]', '2026-09-22T01:00:00')"
        )

    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "checkpoint_health",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )
    assert result["rows"] == [
        {"trigger": "idle", "status": "failed", "mode": "cold", "n": 1,
         "recovered": 0, "unrecovered": 1},
    ]


def test_checkpoint_health_aggregates_large_scoped_history_within_deadline(
    isolated_db, monkeypatch
):
    """Avoid one later-checkpoint scan for every failed checkpoint."""
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES (?, 'steve-p1', 0, 1, 'm', 'idle', 'cold', 'failed', "
            "'x', 'x', 'x', 'x', 0, '[]', '2026-09-22T01:00:00')",
            [(f"failed-{index}",) for index in range(20_000)],
        )
        db.execute(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES ('installed-after-failures', 'steve-p1', 0, 1, 'm', 'idle', "
            "'cold', 'installed', 'x', 'x', 'x', 'x', 0, '[]', "
            "'2026-09-22T02:00:00')"
        )

    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "checkpoint_health",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )

    assert result["rows"] == [
        {"trigger": "idle", "status": "failed", "mode": "cold", "n": 20_000,
         "recovered": 20_000, "unrecovered": 0},
        {"trigger": "idle", "status": "installed", "mode": "cold", "n": 1,
         "recovered": 0, "unrecovered": 0, "zero_entry": 1, "limit_refusal": 0},
    ]


@pytest.mark.parametrize(
    "legacy_category", [None, 42, "PRIVATE-CONTENT-IN-OLD-RECORD", "unclear_scope"]
)
def test_lease_review_metric_never_returns_untrusted_category(
    isolated_db, monkeypatch, legacy_category
):
    from infra import audit_reads
    from infra.host_access_leases import record_application_review, request_lease

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        requested = request_lease(
            "steve-p1", purpose="Read audit", plan=["Read"], duration_seconds=60,
            now=datetime(2026, 9, 22, 12), db=db,
        )
        record_application_review(
            requested["id"],
            expected_revision=requested["revision"],
            application_hash=requested["application_hash"],
            allowed=False,
            reviewer_model="native/reviewer",
            review_result={
                "reason": "PRIVATE-CONTENT-IN-OLD-RECORD",
                **({"reason_category": legacy_category} if legacy_category else {}),
            },
            now=datetime(2026, 9, 22, 12), db=db,
        )
    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "lease_reviews",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )
    expected_category = "unclear_scope" if legacy_category == "unclear_scope" else "unknown"
    assert result["rows"] == [
        {"state": "rejected", "reason_category": expected_category, "n": 1}
    ]
    assert "PRIVATE-CONTENT" not in json.dumps(result)
    if legacy_category is None:
        with sqlite3.connect(isolated_db) as db:
            db.execute(
                "UPDATE host_access_leases SET application_review_result=? WHERE id=?",
                ("PRIVATE-MALFORMED-REVIEW{", requested["id"]),
            )
        malformed = audit_reads.read_audit_metric(
            "steve-p1", "steve", "lease_reviews",
            since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
        )
        assert malformed["rows"] == [
            {"state": "rejected", "reason_category": "unknown", "n": 1}
        ]
        assert "PRIVATE-MALFORMED" not in json.dumps(malformed)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES ('steve-live','steve','p1','Live','t','t')"
        )
        db.execute(
            "UPDATE threads SET lifecycle_state='archived', archived_reason='user' "
            "WHERE id='steve-p1'"
        )
    hidden = audit_reads.read_audit_metric(
        "steve-live", "steve", "lease_reviews",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    )
    assert hidden["rows"] == []


def test_missing_audit_store_returns_unavailable(tmp_path, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", tmp_path / "missing.db")
    with pytest.raises(audit_reads.AuditReadError) as unavailable:
        audit_reads.read_audit_metric("caller", "owner", "stored_message_pressure")
    assert unavailable.value.category == "unavailable"
    assert "reviewed lease" in unavailable.value.detail


def test_audit_telemetry_records_only_metric_and_outcome(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    events = []
    monkeypatch.setattr(
        audit_reads, "emit_product_event",
        lambda category, action, **kwargs: events.append((category, action, kwargs)),
    )
    audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")
    with pytest.raises(audit_reads.AuditReadError):
        audit_reads.read_audit_metric("leksi-p1", "steve", "stored_message_pressure")
    assert events == [
        ("audit_read", "succeeded", {"properties": {"metric": "stored_message_pressure"}}),
        ("audit_read", "denied", {"properties": {
            "metric": "stored_message_pressure", "category": "scope_denied"
        }}),
    ]


def test_an_audit_read_past_its_deadline_answers_its_own_timeout(isolated_db, monkeypatch):
    """What the read that ran out of time tells the caller, both window shapes.

    The read stops here for the reason #4049 is about -- its window is gone by the time its
    first statement starts -- and the interrupt a running read takes maps to this same answer.
    """
    from infra import audit_reads

    _seed(isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES (?,'steve-p1','user','x','t',?)",
            [(f"bulk-{i}", i + 2) for i in range(3000)],
        )
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    monkeypatch.setattr(audit_reads, "TIMEOUT_SECONDS", 0)
    with pytest.raises(audit_reads.AuditReadError) as timed_out:
        audit_reads.read_audit_metric("steve-p1", "steve", "stored_message_pressure")
    assert timed_out.value.category == "timeout"
    assert "since and until" in timed_out.value.detail
    with pytest.raises(audit_reads.AuditReadError) as narrowed_timeout:
        audit_reads.read_audit_metric(
            "steve-p1", "steve", "stored_message_pressure",
            since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
        )
    assert narrowed_timeout.value.category == "timeout"
    assert "narrow the activity window" in narrowed_timeout.value.detail


#: The read's deadline and the per-row cost of its slowest step in the test below, and the
#: hang guard the read must stay inside. The guard is many times the deadline, not a
#: millisecond budget: the row count is sized so a read with no interrupt runs past it.
_DEADLINE_SECONDS = 0.3
_SLEEP_PER_ROW_SECONDS = 0.02
_SLOW_ROWS = 1000  # about 20 s of sleeping steps if nothing interrupts the read
_HANG_GUARD_SECONDS = 10


@pytest.mark.asyncio
async def test_a_read_whose_steps_are_slow_stops_near_its_deadline(isolated_db, monkeypatch):
    """#4049: the deadline bounds the read's wall time, not its SQLite step count.

    Every row's classification here sleeps inside SQLite, so a million VM steps run far past
    the deadline and the in-VM checks alone cannot stop the read in time. What stops
    it is the interrupt the awaiting tool arms on the event loop. The assertion is a hang guard:
    without that interrupt the read runs to the end of its 1,000 rows and this fails.
    """
    from infra import audit_reads
    from tools.audit_reads import AuditReadTool

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    monkeypatch.setattr(audit_reads, "TIMEOUT_SECONDS", _DEADLINE_SECONDS)
    register = audit_reads._register_functions

    def sleeping_functions(db):
        """The real classifiers, with the usage-limit one costing time per row."""
        register(db)
        db.create_function(
            "usage_limit_refusal", 2,
            lambda harness, text: (time.sleep(_SLEEP_PER_ROW_SECONDS), 0)[1],
        )

    monkeypatch.setattr(audit_reads, "_register_functions", sleeping_functions)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at,raw_result,continuity_snapshot_json) "
            "VALUES (?,'steve-p1',0,1,'m','idle','warm','installed','x','x',"
            "'claude-code','x',0,'[]','2026-09-22T02:00:00',?, '[]')",
            [(f"slow-{index}", "429 you have hit your usage limit")
             for index in range(_SLOW_ROWS)],
        )

    started = time.monotonic()
    answer = json.loads(await AuditReadTool().execute(
        _thread_id="steve-p1", metric="checkpoint_health",
        since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
    ))
    elapsed = time.monotonic() - started

    assert answer["error"] == "timeout"
    assert elapsed < _HANG_GUARD_SECONDS, (
        f"the read ran {elapsed:.2f}s against a {_DEADLINE_SECONDS}s deadline"
    )


@pytest.mark.asyncio
async def test_a_statement_that_starts_after_the_window_went_never_starts(isolated_db,
                                                                         monkeypatch):
    """#4049, the case the review at e8c81ce7 reproduced: the window went between statements.

    The deadline passes while the read is in Python, not inside a statement, so the loop's
    interrupt lands on an idle connection and SQLite drops it. On e8c81ce7 the statement after
    the gap then ran with only the DEADLINE_CHECK_STEPS check: this read took the full twenty
    seconds of its slow statement. With the deadline checked before every statement starts,
    the statement after the gap never starts and the read answers its own timeout. The
    assertion is a hang guard, not a millisecond budget: without the pre-statement check this
    fails, because the read runs its 1,000 slow rows to the end.
    """
    from infra import audit_reads
    from infra.sqlite_deadline import interrupt_at

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at,raw_result,continuity_snapshot_json) "
            "VALUES (?,'steve-p1',0,1,'m','idle','warm','installed','x','x',"
            "'claude-code','x',0,'[]','2026-09-22T02:00:00',?, '[]')",
            [(f"gap-{index}", "[]") for index in range(_SLOW_ROWS)],
        )

    def gap_then_slow_statement(db, user_id, since, until, limit):
        """A reader that waits between its two statements, then reads slowly."""
        time.sleep(0.5)  # the Python gap: an interrupt landing here is a no-op in SQLite
        db.create_function(
            "slow_row", 1,
            lambda value: (time.sleep(_SLEEP_PER_ROW_SECONDS), value)[1],
        )
        return db.execute("SELECT count(slow_row(id)) AS n FROM checkpoints").fetchall()

    started = time.monotonic()
    async with interrupt_at(_DEADLINE_SECONDS) as deadline:
        with pytest.raises(audit_reads.AuditReadError) as timed_out:
            await asyncio.to_thread(
                audit_reads.read_audit_metric, "steve-p1", "steve", "usage_by_kind",
                since="2026-09-22T00:00:00Z", until="2026-09-23T00:00:00Z",
                readers={"usage_by_kind": gap_then_slow_statement}, deadline=deadline,
            )
    elapsed = time.monotonic() - started

    assert timed_out.value.category == "timeout"
    assert elapsed < _HANG_GUARD_SECONDS, (
        f"the read ran {elapsed:.2f}s against a {_DEADLINE_SECONDS}s deadline"
    )


def test_http_route_authenticates_and_refuses_foreign_thread(isolated_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth_fixtures import OWNER_TOKEN
    from api.audit_reads import router
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    url = "/api/audit/threads/steve-p1/metrics/stored_message_pressure"
    assert client.get(url).status_code == 401
    owned = client.get(url, headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert owned.status_code == 200
    assert owned.json()["rows"][0]["thread_id"] == "steve-p1"
    foreign = client.get(
        "/api/audit/threads/leksi-p1/metrics/stored_message_pressure",
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
    )
    assert foreign.status_code == 403
    assert foreign.json()["detail"]["category"] == "scope_denied"
    monkeypatch.setattr(audit_reads, "TIMEOUT_SECONDS", 0)
    timeout = client.get(url, headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert timeout.status_code == 503
    assert timeout.json()["detail"]["category"] == "timeout"
    assert "since and until" in timeout.json()["detail"]["next"]
    narrowed = client.get(
        url, headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        params={"since": "2026-09-22T00:00:00Z", "until": "2026-09-23T00:00:00Z"},
    )
    assert narrowed.status_code == 503
    assert "narrow the activity window" in narrowed.json()["detail"]["next"]


CLAUDE = "external_harness:claude-code"
CODEX_ID = "0123456789abcdef01234567"


def test_plan_activity_scopes_real_plan_events_and_turns(isolated_db, monkeypatch):
    from datetime import timedelta, timezone
    from infra import audit_reads
    from plans import service

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    now = datetime.now(timezone.utc)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        for thread in ("steve-p1", "leksi-p1"):
            plan = service.ensure_plan("thread", thread, db=db)
            service.add_node(plan.id, kind="task", title="secret title",
                             acceptance_criteria="secret criteria", actor_id=thread, db=db)
            db.execute(
                "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
                "started_at,boot_epoch) VALUES (?,?,0,'test','completed',?,'boot')",
                (f"turn-{thread}", thread, now.isoformat()),
            )
        db.commit()
    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "plan_activity",
        since=(now - timedelta(hours=1)).isoformat(),
        until=(now + timedelta(hours=1)).isoformat(),
    )
    row = result["rows"][0]
    assert result["scope"] == "caller_user"
    assert row["active_agent_days"] == 1
    assert sum(item["n"] for item in row["nodes_created_per_day"]) == 1
    assert row["plan_read_calls"] is None
    assert {"active_agent_days", "plan_update_calls", "plan_read_calls", "conductor_adds",
            "stale_open_tasks", "owed_verdicts"} <= set(row["definitions"])
    assert row["owed_verdicts"]["owed"] == 0
    assert "secret" not in json.dumps(result)
    assert "steve-p1" not in json.dumps(result)
    with pytest.raises(audit_reads.AuditReadError, match="seven days"):
        audit_reads.read_audit_metric("steve-p1", "steve", "plan_activity",
            since=(now - timedelta(days=8)).isoformat(), until=now.isoformat())


def test_receipted_mutation_callers_are_reviewed_for_activity_exclusions():
    import ast
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    callers = set()
    receipt_writers = set()
    for path in backend.rglob("*.py"):
        relative = path.relative_to(backend)
        if relative.parts[0] == "tests" or relative.as_posix() == "tools/plans.py":
            continue
        tree = ast.parse(path.read_text())
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and isinstance(node.func.value, ast.Name) and node.func.value.id == "receipts"
               and node.func.attr == "record" for node in ast.walk(tree)):
            receipt_writers.add(relative.as_posix())
        if any(isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name) and node.func.id == "mutate" or
            isinstance(node.func, ast.Attribute) and node.func.attr == "mutate"
        ) for node in ast.walk(tree)):
            callers.add(relative.as_posix())
    assert callers == {"api/plans.py", "infra/onboarding_events.py",
                       "onboarding/app_first_run.py", "plans/delegate_attach.py"}
    # Every automated write keys itself through the builders plan_activity
    # excludes, so neither a changed key nor a new automated write is counted.
    # api/plans.py writes as the person, whom the count never includes.
    for relative in callers - {"api/plans.py"}:
        tree = ast.parse((backend / relative).read_text())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id == "mutate" or
                isinstance(node.func, ast.Attribute) and node.func.attr == "mutate"
            )):
                continue
            key = next((kw.value for kw in node.keywords if kw.arg == "mutation_id"), None)
            assert isinstance(key, ast.Call) and "automated_mutation_keys" in ast.unparse(key.func), (
                f"{relative}:{node.lineno} keys an automated plan write outside automated_mutation_keys")
    assert receipt_writers == {"plans/boundary.py", "plans/decisions.py", "plans/decision_writes.py",
                               "plans/delegation_needs.py", "plans/system_user_steps.py"}


def _seed_seat_usage(path) -> None:
    _seed(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO vendor_accounts (id,connection_id,name,created_at,updated_at) "
            "VALUES ('acct-a','conn','Seat A','t','t')"
        )
        db.execute(
            "UPDATE threads SET lifecycle_state='archived' WHERE id='steve-p2'"
        )
        db.executemany(
            "INSERT INTO llm_usage (id,thread_id,vendor_account_id,model,source,prompt_tokens,"
            "completion_tokens,cache_creation_tokens,cache_read_tokens,total_tokens,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("u1", "steve-p1", "acct-a", "claude-code/x", CLAUDE, 100, 10, 40, 1000, 1150,
                 "2026-09-22T00:00:00"),
                # Other project of the same user, archived thread: still counts.
                ("u2", "steve-p2", "acct-a", "claude-code/x", CLAUDE, 20, 2, 0, 500, 522,
                 "2026-09-22T12:00:00.5"),
                # Unattributed subscription traffic, one row per harness.
                (CODEX_ID, "steve-p1", None, "codex/gpt-6.1-sol", "external_harness:codex",
                 7, 1, 0, 0, 8, "2026-09-23T00:00:00"),
                ("u4", "steve-p1", None, "claude-code/y", CLAUDE, 3, 1, 0, 0, 4,
                 "2026-09-23T01:00:00"),
                # Unattributed API-key and local traffic is excluded.
                ("u5", "steve-p1", None, "anthropic/claude", "conversation", 999, 999, 0, 0, 1998,
                 "2026-09-23T02:00:00"),
                ("u6", "steve-p1", None, "omlx@x/qwen", "conversation", 999, 999, 0, 0, 1998,
                 "2026-09-23T02:00:00"),
                # Another user's usage, even on the same account, is excluded.
                ("u7", "leksi-p1", "acct-a", "claude-code/x", CLAUDE, 5000, 5000, 0, 0, 10000,
                 "2026-09-23T03:00:00"),
                # A total that disagrees with its buckets fails Measurement's contract.
                ("u9", "steve-p1", "acct-a", "claude-code/x", CLAUDE, 1, 1, 0, 0, 99,
                 "2026-09-23T04:00:00"),
                # Window end is exclusive.
                ("u8", "steve-p1", "acct-a", "claude-code/x", CLAUDE, 9000, 0, 0, 0, 9000,
                 "2026-09-29T00:00:00"),
            ],
        )


def test_seat_usage_sums_per_account_scoped_to_user(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed_seat_usage(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    result = audit_reads.read_audit_metric(
        "steve-p1", "steve", "seat_usage",
        since="2026-09-22T00:00:00Z", until="2026-09-29T00:00:00Z",
    )
    assert result["scope"] == "caller_user"
    assert result["rows"] == [
        {"account_id": None, "account_name": None, "harness": "claude-code", "calls": 1,
         "excluded_calls": 0, "prompt": 3, "completion": 1, "cache_write": 0, "cache_read": 0, "total": 4},
        {"account_id": None, "account_name": None, "harness": "codex", "calls": 1,
         "excluded_calls": 0, "prompt": 7, "completion": 1, "cache_write": 0, "cache_read": 0, "total": 8},
        # u9 fails the contract: counted as a call and excluded, its tokens left out.
        {"account_id": "acct-a", "account_name": "Seat A", "harness": None, "calls": 3,
         "excluded_calls": 1, "prompt": 120, "completion": 12, "cache_write": 40, "cache_read": 1500,
         "total": 1672},
    ]
    assert "steve-p" not in json.dumps(result)


def test_seat_usage_window_bounds_and_length(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed_seat_usage(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    # Start inclusive (u1 at exactly since), end exclusive (u2 at 12:00:00.5).
    narrow = audit_reads.read_audit_metric(
        "steve-p1", "steve", "seat_usage",
        since="2026-09-22T00:00:00Z", until="2026-09-22T12:00:00Z",
    )
    assert [(r["account_id"], r["calls"]) for r in narrow["rows"]] == [("acct-a", 1)]
    # Seven days exactly is accepted; one second more is refused.
    audit_reads.read_audit_metric(
        "steve-p1", "steve", "seat_usage",
        since="2026-09-22T00:00:00Z", until="2026-09-29T00:00:00Z",
    )
    with pytest.raises(audit_reads.AuditReadError) as long_window:
        audit_reads.read_audit_metric(
            "steve-p1", "steve", "seat_usage",
            since="2026-09-22T00:00:00Z", until="2026-09-29T00:00:01Z",
        )
    assert long_window.value.category == "invalid_window"
    with pytest.raises(audit_reads.AuditReadError):
        audit_reads.read_audit_metric("steve-p1", "steve", "seat_usage")


_HEALTH_WINDOW = {"since": "2026-09-22T00:00:00Z", "until": "2026-09-23T00:00:00Z"}
_NARRATIVE = "Decisions so far and what is next. " * 20
_USAGE_LIMIT_TEXT = "You've hit your session limit · resets 10am (America/Los_Angeles)"
_ENTRY_LIST = '[{"field":"decisions","entry_id":1,"body":{"text":"keep"}}]'


def _health_rows(isolated_db, monkeypatch, checkpoints, *, thread="steve-p1"):
    """Seed installed/other checkpoints, then read checkpoint_health for ``thread``.

    Each checkpoint is (id, thread_id, status, mode, started_at, raw_result, snapshot, harness).
    """
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.executemany(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at,raw_result,continuity_snapshot_json) "
            "VALUES (?,?,0,1,'m','idle',?,?,'x','x',?,'x',0,'[]',?,?,?)",
            [(cid, tid, mode, status, harness, started, raw, snap)
             for cid, tid, status, mode, started, raw, snap, harness in checkpoints],
        )
    return audit_reads.read_audit_metric(
        thread, "steve", "checkpoint_health", **_HEALTH_WINDOW
    )["rows"]


def _installed(cid, *, mode="warm", raw=_NARRATIVE, snap=_ENTRY_LIST, harness="claude-code",
               thread="steve-p1", started="2026-09-22T02:00:00"):
    return (cid, thread, "installed", mode, started, raw, snap, harness)


def test_checkpoint_health_splits_rows_by_mode(isolated_db, monkeypatch):
    rows = _health_rows(isolated_db, monkeypatch, [
        _installed("w1"), _installed("w2"), _installed("k1", mode="cold"),
    ])
    assert [(row["mode"], row["n"]) for row in rows] == [("cold", 1), ("warm", 2)]


def test_checkpoint_health_counts_zero_entry_installs_only_when_readable(isolated_db, monkeypatch):
    rows = _health_rows(isolated_db, monkeypatch, [
        _installed("empty", snap="[]"),
        _installed("null-snapshot", snap=None),
        _installed("full", snap=_ENTRY_LIST),
        _installed("garbled", snap="{not json"),
        _installed("not-a-list", snap='{"entries":[]}'),
    ])
    assert len(rows) == 1
    assert rows[0]["n"] == 5
    # Empty and NULL read as no entries (as read_continuity_snapshot reads them);
    # a garbled snapshot and a non-list one are unreadable, never zero.
    assert rows[0]["zero_entry"] == 2


def test_checkpoint_health_counts_limit_refusal_by_the_canonical_classifier(isolated_db, monkeypatch):
    rows = _health_rows(isolated_db, monkeypatch, [
        _installed("limited-claude", raw=_USAGE_LIMIT_TEXT),
        _installed("limited-codex", raw="You've hit your usage limit.", harness="codex"),
        _installed("narrative", raw=_NARRATIVE),
        # Longer than a provider refusal: a narrative that merely discusses billing.
        _installed("long-talk", raw="We discussed the billing quota in detail. " * 40),
        ("failed-limit", "steve-p1", "failed", "warm", "2026-09-22T03:00:00", _USAGE_LIMIT_TEXT, None, "claude-code"),
    ])
    by_status = {row["status"]: row for row in rows}
    assert by_status["installed"]["n"] == 4
    assert by_status["installed"]["limit_refusal"] == 2
    # Only installed rows carry the two counts; no row carries text or a thread id.
    assert "zero_entry" not in by_status["failed"] and "limit_refusal" not in by_status["failed"]
    assert all(set(row) <= {
        "trigger", "status", "mode", "n", "recovered", "unrecovered", "zero_entry", "limit_refusal",
    } for row in rows)


def test_checkpoint_health_failure_recovered_after_the_window_counts_as_recovered(
    isolated_db, monkeypatch
):
    """Recovery is looked up across the thread's history, not only inside the window."""
    rows = _health_rows(isolated_db, monkeypatch, [
        ("late-failure", "steve-p1", "failed", "warm", "2026-09-22T23:00:00", None, None, "claude-code"),
        _installed("next-day-install", started="2026-09-23T01:00:00"),
        ("still-failed", "steve-p2", "failed", "warm", "2026-09-22T23:00:00", None, None, "claude-code"),
    ])
    assert [(row["status"], row["n"], row["recovered"], row["unrecovered"]) for row in rows] == [
        ("failed", 1, 1, 0),
    ]


def test_checkpoint_health_size_guards_decide_by_characters_not_bytes(isolated_db, monkeypatch):
    """The byte guards in front of both tests never change which rows count.

    A refusal of at most LIMIT_REFUSAL_MAX_CHARS characters can run to four bytes a
    character, so it still counts when its bytes pass that many; a text past four
    bytes a character is skipped unread. An empty list written with spacing is
    still empty within the snapshot's byte bound.
    """
    from infra import audit_checkpoint_health

    limit = audit_checkpoint_health.LIMIT_REFUSAL_MAX_CHARS
    # Three bytes a character: under the character limit, over it in bytes.
    multibyte_refusal = _USAGE_LIMIT_TEXT + " " + "再" * (limit - len(_USAGE_LIMIT_TEXT) - 1)
    assert len(multibyte_refusal) == limit and len(multibyte_refusal.encode()) > 2 * limit
    oversized = _USAGE_LIMIT_TEXT + " " + "x" * (4 * limit)
    rows = _health_rows(isolated_db, monkeypatch, [
        _installed("multibyte-refusal", raw=multibyte_refusal),
        _installed("oversized-refusal", raw=oversized),
        _installed("spaced-empty", snap="[ ]"),
    ])
    assert rows[0]["n"] == 3
    assert rows[0]["limit_refusal"] == 1
    assert rows[0]["zero_entry"] == 1


def test_checkpoint_health_counts_only_the_window_and_caller_project(isolated_db, monkeypatch):
    rows = _health_rows(isolated_db, monkeypatch, [
        _installed("old", started="2026-08-01T00:00:00"),
        _installed("before", started="2026-09-21T23:59:59"),
        # Another stored ISO form (space separator) sorts below the "T" form as text.
        _installed("spaced", started="2026-09-22 00:00:01"),
        _installed("at-start", started="2026-09-22T00:00:00"),
        _installed("inside", started="2026-09-22T23:59:59.999999"),
        _installed("at-end", started="2026-09-23T00:00:00"),
        _installed("other-project", thread="steve-p2"),
        _installed("other-user", thread="leksi-p1"),
    ])
    assert [row["n"] for row in rows] == [3]


def test_checkpoint_health_empty_window_returns_no_rows(isolated_db, monkeypatch):
    assert _health_rows(isolated_db, monkeypatch, [
        _installed("elsewhere", started="2026-01-01T00:00:00"),
    ]) == []


def test_checkpoint_health_denies_a_thread_outside_any_project(isolated_db, monkeypatch):
    from infra import audit_reads

    _seed(isolated_db)
    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at) "
            "VALUES ('no-project','steve',NULL,'N','t','t')"
        )
    with pytest.raises(audit_reads.AuditReadError) as denied:
        audit_reads.read_audit_metric("no-project", "steve", "checkpoint_health", **_HEALTH_WINDOW)
    assert denied.value.category == "scope_denied"


def test_checkpoint_health_result_limit_still_holds(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "MAX_ROWS", 1)
    with pytest.raises(audit_reads.AuditReadError) as limited:
        _health_rows(isolated_db, monkeypatch, [
            _installed("warm-one"), _installed("cold-one", mode="cold"),
        ])
    assert limited.value.category == "result_limit"


def test_checkpoint_health_starts_reading_at_the_windows_first_checkpoint(isolated_db, monkeypatch):
    """The read skips older checkpoints by generation order, not by reading each one's started_at."""
    from infra import audit_checkpoint_health

    _health_rows(isolated_db, monkeypatch, [
        _installed(f"day-{day}", started=f"2026-09-{day:02d}T12:00:00") for day in range(1, 31)
    ])
    with sqlite3.connect(isolated_db) as db:
        first = audit_checkpoint_health.first_order_in_window(db, "2026-09-22T00:00:00+00:00")
        day_21 = db.execute("SELECT generation_order FROM checkpoints WHERE id='day-21'").fetchone()[0]
        day_20 = db.execute("SELECT generation_order FROM checkpoints WHERE id='day-20'").fetchone()[0]
    # One day of margin: the day before the window is still read, the one before that is not.
    assert day_20 < first <= day_21


def test_checkpoint_health_classifies_rows_in_a_block_that_does_not_group_them(
    isolated_db, monkeypatch
):
    """Reading a long text inside a grouping costs the text's whole contents.

    SQLite answers a column's length from the row's stored size only in a query
    block without a GROUP BY: grouping drops that decode, so a checkpoint's
    narrative is read however it is guarded once the block that names it groups.
    The read therefore classifies each row in ``classified``, a block SQLite
    materializes, and groups those small results instead. This holds that shape —
    checkpoint rows are read inside the block, any other read of the table uses
    only an index that covers it (the latest install of a thread with a failure),
    and the grouping reads the block rather than the table. What the shape saves is measured, not asserted here:
    a timing assertion in a suite is noise, and the cost only shows on a fixture
    of gigabytes.
    """
    from infra import audit_checkpoint_health, audit_reads

    statement = audit_checkpoint_health._CHECKPOINT_HEALTH_SQL
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        audit_reads._register_functions(db)
        # The plan's shape does not depend on the values, so the statement is
        # planned with unbound parameters rather than a second copy of its own.
        plan = db.execute(
            "EXPLAIN QUERY PLAN " + statement, (None,) * statement.count("?")
        ).fetchall()
    details = [row["detail"] for row in plan]
    blocks = [row["id"] for row in plan if row["detail"] == "MATERIALIZE classified"]
    assert len(blocks) == 1, details
    by_id = {row["id"]: row for row in plan}

    def inside_block(row) -> bool:
        parent = row["parent"]
        while parent in by_id:
            if parent == blocks[0]:
                return True
            parent = by_id[parent]["parent"]
        return False

    reading_table = [row for row in plan if "checkpoints" in row["detail"]]
    assert reading_table, details
    assert any(inside_block(row) for row in reading_table), details
    assert all(
        inside_block(row) or "USING COVERING INDEX" in row["detail"] for row in reading_table
    ), details
    assert "SCAN classified" in details, details
