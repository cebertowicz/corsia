"""restart_holds: rendered restart size per kind of thread, on installed checkpoints.

Fixtures build on the shared checkpoint-retrieval helpers so the checkpoint rows
are the ones capture and install actually leave, and drive the metric through
``read_audit_metric`` with the real readers map, the way the tool calls it.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from tests.checkpoint_retrieval_fixtures import _install_checkpoint

SINCE = "2026-12-09T00:00:00Z"
UNTIL = "2026-12-16T00:00:00Z"
STARTED = "2026-12-10T00:00:00"
INSTALLED = "2026-12-10T00:05:01"


def _seed_threads(db: sqlite3.Connection) -> None:
    db.executemany(
        "INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
        [("p1", "Shared", "t", "t"), ("p2", "Other", "t", "t")],
    )
    db.executemany(
        "INSERT INTO threads (id,user_id,project_id,title,created_at,updated_at,"
        "agent_enabled,spawned_by) VALUES (?,?,?,?,?,?,?,?)",
        [
            ("agent-1", "steve", "p1", "A", "t", "t", 1, None),
            ("worker-1", "steve", "p1", "W", "t", "t", 0, "agent-1"),
            ("chat-1", "steve", "p1", "C", "t", "t", 0, None),
            ("foreign-user", "leksi", "p1", "F", "t", "t", 0, None),
            ("other-proj", "steve", "p2", "O", "t", "t", 0, None),
        ],
    )


def _install(db, thread_id: str, *, cid: str, narrative: str = "the story",
             continuity=None, artifact=None, plan=None, through_seq: int = 100,
             source_harness: str = "native") -> None:
    _install_checkpoint(
        db, thread_id=thread_id, narrative=narrative,
        continuity=continuity if continuity is not None else [],
        checkpoint_id=cid,
    )
    db.execute(
        "UPDATE checkpoints SET started_at=?, installed_at=?, captured_at=?,"
        " through_seq=?, source_harness=?, artifact_snapshot_json=?,"
        " plan_status_snapshot_json=? WHERE id=?",
        (STARTED, INSTALLED, INSTALLED, through_seq, source_harness, artifact, plan, cid),
    )
    db.commit()


def _add_receipt(db, thread_id: str, *, seq: int, receipt: dict) -> None:
    db.execute(
        "INSERT INTO messages (id,thread_id,role,content,created_at,seq,metadata) "
        "VALUES (?,?,'assistant','x','t',?,?)",
        (f"msg-{thread_id}-{seq}", thread_id, seq,
         json.dumps({"turn_id": f"turn-{seq}", "context_usage": receipt})),
    )
    db.commit()


def _add_manifest_turn(db, thread_id: str, *, tokens: int, started_at: str = INSTALLED) -> None:
    db.execute(
        "INSERT INTO context_manifests (id,harness,selector,resolved_model,"
        "resolved_model_source,entries_json,entry_count,created_at) "
        "VALUES (?, 'claude-code', NULL, NULL, NULL, ?, 1, 't')",
        (f"gm-{thread_id}", json.dumps(
            [{"source_id": "s", "prompt_tokens": tokens, "inclusion": "included"}])),
    )
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,"
        "ended_at,boot_epoch,context_manifest_id,context_manifest_status) "
        "VALUES (?,? ,0,'m','completed',?,?, 'b', ?, 'recorded')",
        (f"turn-{thread_id}", thread_id, started_at, started_at, f"gm-{thread_id}"),
    )
    db.commit()


def _read(db_path, *, since: str = SINCE, until: str = UNTIL, readers=None):
    from infra import audit_reads
    from api.audit_metric_readers import READERS

    return audit_reads.read_audit_metric(
        "agent-1", "steve", "restart_holds", since=since, until=until,
        readers=readers if readers is not None else READERS,
    )


def test_each_part_per_kind(isolated_db, monkeypatch):
    from core.checkpoint_render import CHECKPOINT_NARRATIVE_HEADER
    from core.checkpoint_snapshot_render import render_artifact_snapshot, render_plan_status_snapshot
    from core.continuity_render import render_continuity_entries
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        entries = [
            {"entry_id": 1, "field": "active_constraints",
             "body": {"statement": "keep it read-only"}, "revision": 1},
        ]
        snapshot = json.dumps(entries)
        artifact = json.dumps({"rows": [{"id": "a1", "title": "T", "integration": "i",
                                         "type": "t", "locator": "l", "owns": True}],
                               "omitted_count": 2})
        plan = json.dumps({"state": "active"})
        for thread_id, cid in (("agent-1", "cp-a"), ("worker-1", "cp-w"), ("chat-1", "cp-c")):
            _install(db, thread_id, cid=cid, narrative="the story", continuity=entries,
                     artifact=artifact, plan=plan, through_seq=100,
                     source_harness="claude-code")
            for seq in (101, 102):
                db.execute(
                    "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
                    "VALUES (?,?,'user',?,'t',?)", (f"m-{thread_id}-{seq}", thread_id, "y" * 40, seq))
            _add_receipt(db, thread_id, seq=103, receipt={
                "tool_def_tokens": 777, "token_usage_available": True,
                "token_source": "measured", "harness": "claude-code"})
            _add_manifest_turn(db, thread_id, tokens=4321)
        db.commit()

    result = _read(isolated_db)
    assert result["scope"] == "caller_user_and_project"
    assert {row["kind"] for row in result["rows"]} == {
        "persistent_agent", "temporary_worker", "other_chat"}
    for row in result["rows"]:
        assert row["checkpoints"] == 1
        parts = row["parts"]
        assert parts["summary"]["bytes"]["total"] == len(
            (CHECKPOINT_NARRATIVE_HEADER + "the story").encode("utf-8"))
        assert parts["saved_entries"]["bytes"]["total"] == len(
            render_continuity_entries(snapshot).encode("utf-8"))
        assert parts["plan_status"]["bytes"]["total"] == len(
            render_plan_status_snapshot(plan).encode("utf-8"))
        assert parts["files_list"]["bytes"]["total"] == len(
            render_artifact_snapshot(artifact).encode("utf-8"))
        # Two 40-char messages plus the receipt message's 'x': all after the boundary.
        assert parts["kept_messages"]["bytes"]["total"] == 81
        assert parts["kept_messages"]["approx_tokens"]["total"] == 81 // 4
        assert parts["instructions_tokens"]["tokens"]["total"] == 4321
        assert parts["instructions_tokens"]["not_from_checkpoint"] is True
        assert parts["instructions_tokens"]["estimate"] is True
        tools = parts["tool_definition_tokens"]
        assert tools["tokens"]["total"] == 777
        assert tools["not_from_checkpoint"] is True and tools["estimate"] is True
        assert "CORSIA MCP" in tools["caveat"]


def test_saved_entries_rendered_is_smaller_than_stored(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        # A non-full field: the renderer collapses it to one index line.
        entries = [
            {"entry_id": 7, "field": "facts",
             "body": {"statement": "z" * 900, "evidence": "e" * 900}, "revision": 1},
        ]
        snapshot = json.dumps(entries)
        _install(db, "agent-1", cid="cp-big", continuity=entries)
        db.commit()
    row = _read(isolated_db)["rows"][0]
    part = row["parts"]["saved_entries"]
    assert part["bytes"]["total"] < len(snapshot.encode("utf-8"))
    assert part["bytes"]["total"] < 300


def test_null_snapshots_count_not_captured_and_unreadable_counts(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-null", continuity=[], artifact=None, plan=None)
        db.execute(
            "UPDATE checkpoints SET continuity_snapshot_json=NULL, raw_result=NULL "
            "WHERE id='cp-null'")
        _install(db, "worker-1", cid="cp-bad", continuity=None)
        db.execute(
            "UPDATE checkpoints SET continuity_snapshot_json='{not json' "
            "WHERE id='cp-bad'")
        db.commit()
    rows = {row["kind"]: row for row in _read(isolated_db)["rows"]}
    agent = rows["persistent_agent"]["parts"]
    assert agent["summary"]["not_captured"] == 1
    assert agent["saved_entries"]["not_captured"] == 1
    assert agent["files_list"]["not_captured"] == 1
    assert agent["plan_status"]["not_captured"] == 1
    worker = rows["temporary_worker"]["parts"]
    assert worker["saved_entries"]["unreadable"] == 1
    assert worker["saved_entries"]["bytes"]["total"] == 0


def test_other_users_and_projects_are_excluded(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        for thread_id, cid in (("foreign-user", "cp-f"), ("other-proj", "cp-o")):
            _install(db, thread_id, cid=cid, narrative="FOREIGN SECRET" * 100)
        db.commit()
    dumped = json.dumps(_read(isolated_db))
    assert "FOREIGN SECRET" not in dumped
    assert "foreign-user" not in dumped and "other-proj" not in dumped


def test_seven_day_window_is_enforced(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with pytest.raises(audit_reads.AuditReadError) as refused:
        _read(isolated_db, since="2026-12-01T00:00:00Z", until="2026-12-09T00:00:01Z")
    assert refused.value.category == "invalid_window"


def test_deadline_path_refuses(isolated_db, monkeypatch):
    import api.audit_restart_holds as module
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    monkeypatch.setattr(module, "TIMEOUT_SECONDS", -1.0)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-deadline")
        db.commit()
    with pytest.raises(audit_reads.AuditReadError) as refused:
        _read(isolated_db)
    assert refused.value.category == "timeout"


def test_output_stays_under_the_byte_limit(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        for index in range(20):
            _install(db, "agent-1" if index % 2 else "worker-1", cid=f"cp-{index}",
                     narrative="n" * 3000, continuity=[{"statement": "s" * 500} for _ in range(5)])
        db.commit()
    result = _read(isolated_db)
    assert len(json.dumps(result, separators=(",", ":")).encode("utf-8")) <= audit_reads.MAX_BYTES


def test_native_tool_tokens_are_null_with_a_reason_never_zero(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-native", source_harness="native")
        db.commit()
    rows = {row["kind"]: row for row in _read(isolated_db)["rows"]}
    tools = rows["persistent_agent"]["parts"]["tool_definition_tokens"]
    assert tools["tokens"]["total"] == 0
    assert tools["null_reasons"]["native_unmeasured"] == 1


def test_kept_messages_are_bounded_by_the_install(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        # Two checkpoints on one thread: the first installs at 00:05, the second
        # at 02:00. Messages around the installs decide whose tail each carried.
        _install(db, "agent-1", cid="cp-1", through_seq=100)
        db.execute("UPDATE checkpoints SET installed_at=? WHERE id='cp-1'",
                   ("2026-12-10T00:05:01",))
        _install(db, "agent-1", cid="cp-2", through_seq=102)
        db.execute("UPDATE checkpoints SET started_at=?, installed_at=? WHERE id='cp-2'",
                   ("2026-12-10T01:30:00", "2026-12-10T02:00:00"))
        for seq, created_at, content in (
            (101, "2026-12-10T00:03:00", "a" * 100),   # before the first install
            (102, "2026-12-10T01:00:00", "b" * 200),   # between the installs
            (103, "2026-12-10T03:00:00", "c" * 300),   # after the second install
        ):
            db.execute(
                "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
                "VALUES (?,?,'user',?,?,?)",
                (f"m-bound-{seq}", "agent-1", content, created_at, seq))
        db.commit()
    row = next(r for r in _read(isolated_db)["rows"] if r["kind"] == "persistent_agent")
    kept = row["parts"]["kept_messages"]
    # cp-1 carried only seq 101 (the tail up to its install); seqs 102 and 103
    # were written after it and belong to later restarts. cp-2's boundary
    # (through_seq 102, installed 02:00) carried nothing: seq 103 came after.
    assert kept["bytes"]["total"] == 100
    assert kept["approx_tokens"]["total"] == 25
    assert kept["no_kept_messages"] == 1


@pytest.mark.asyncio
async def test_tool_execute_returns_per_kind_rows(isolated_db, monkeypatch):
    from infra import audit_reads
    from tools.audit_reads import AuditReadTool

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-tool")
        _install(db, "chat-1", cid="cp-tool-chat")
        db.commit()
    result = json.loads(await AuditReadTool().execute(
        metric="restart_holds", since=SINCE, until=UNTIL, _thread_id="agent-1"))
    assert result["metric"] == "restart_holds"
    assert result["scope"] == "caller_user_and_project"
    assert {row["kind"]: row["checkpoints"] for row in result["rows"]} == {
        "persistent_agent": 1, "temporary_worker": 0, "other_chat": 1}