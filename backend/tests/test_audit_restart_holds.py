"""restart_holds: rendered restart size per kind of thread, on installed checkpoints.

Fixtures build on the shared checkpoint-retrieval helpers so the checkpoint rows
are the ones capture and install actually leave, and drive the metric through
``read_audit_metric`` with the real readers map, the way the tool calls it.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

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
    from core.continuity_render import render_continuity_entries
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
        _install(db, "agent-1", cid="cp-big", continuity=entries)
        db.commit()
        snapshot = db.execute(
            "SELECT continuity_snapshot_json FROM checkpoints WHERE id='cp-big'"
        ).fetchone()[0]
    # Select by kind, not position: rows are sorted by kind and other_chat
    # comes first with no checkpoints of its own.
    row = next(r for r in _read(isolated_db)["rows"] if r["kind"] == "persistent_agent")
    part = row["parts"]["saved_entries"]
    # The part is the restart's rendered text measured from what install
    # stored: exactly the renderer's output of the stored snapshot, and
    # smaller than that snapshot itself.
    rendered = render_continuity_entries(snapshot)
    assert part["bytes"]["total"] == len(rendered.encode("utf-8"))
    assert part["bytes"]["total"] < len(snapshot.encode("utf-8"))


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
    # Unreadable leaves no measured value: null with its reason (unreadable)
    # beside it, never a measured zero.
    assert worker["saved_entries"]["bytes"]["total"] is None


def test_entry_survival_counts_the_threads_own_installed_checkpoints(isolated_db, monkeypatch):
    """One entry revision, two of agent-1's own checkpoints, four of chat-1's between.

    agent-1's entry rides its first and last checkpoint, at generation_order 1
    and 6; chat-1's four checkpoints take the orders between. The revision's
    life is the two of its own thread's installed checkpoints, never the
    global order gap of five that other threads' checkpoints inflate it to.
    """
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        entry = {"entry_id": 1, "field": "facts",
                 "body": {"statement": "counts own checkpoints"}, "revision": 1}
        _install(db, "agent-1", cid="cp-a1", continuity=[entry])
        for i in range(4):
            _install(db, "chat-1", cid=f"cp-c{i}", continuity=[])
        _install(db, "agent-1", cid="cp-a2", continuity=[entry])
        db.commit()
    rows = {row["kind"]: row for row in _read(isolated_db)["rows"]}
    # agent-1's entry rode exactly two checkpoints: its own orders 1 and 6.
    assert rows["persistent_agent"]["entry_survival"] == {
        "count": 1, "median": 2, "p90": 2, "max": 2}
    # chat-1's checkpoints indexed no entries: no measured lives at all.
    assert rows["other_chat"]["entry_survival"] == {
        "count": 0, "median": None, "p90": None, "max": None}


def _add_installed_history(db, thread_id: str, size: int) -> None:
    db.executemany(
        "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,through_message_id,trigger,mode,"
        "status,source_harness,source_model,writer_harness,writer_model,continuity_base_revision,"
        "continuity_base_snapshot_json,started_at,installed_at) "
        "VALUES (?,?,0,1,'m','idle','warm','installed','h','m','h','m',0,'[]',?,?)",
        [(f"cp-{thread_id}-{i}", thread_id, STARTED, INSTALLED) for i in range(size)],
    )


def test_entry_survival_cost_does_not_multiply_entries_by_checkpoints(isolated_db):
    """A long-lived agent's history costs its rows once, not once per entry (#4470).

    120 entries each ride all 120 of one agent's checkpoints. Counting per entry
    visits 14,400 checkpoint rows, several SQLite steps each; reading each side
    once visits 240. The window holds no checkpoint, so only history is read.
    """
    from api.audit_restart_holds import read_restart_holds

    size = 120
    steps = 0

    def count_steps() -> int:
        nonlocal steps
        steps += 100
        return 0

    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _add_installed_history(db, "agent-1", size)
        first, last = db.execute("SELECT min(generation_order), max(generation_order) FROM checkpoints").fetchone()
        db.executemany(
            "INSERT INTO checkpoint_entry_search (thread_id,history_epoch,entry_id,revision,field,search_text,"
            "first_generation_order,last_generation_order) VALUES ('agent-1',0,?,1,'facts','x',?,?)",
            [(i + 1, first, last) for i in range(size)],
        )
        db.commit()
        db.set_progress_handler(count_steps, 100)
        rows = read_restart_holds(db, "steve", "p1", "2026-12-14T00:00:00", "2026-12-15T00:00:00", 101)
        db.set_progress_handler(None, 0)
    agent = next(row for row in rows if row["kind"] == "persistent_agent")
    assert agent["entry_survival"] == {"count": size, "median": size, "p90": size, "max": size}
    assert steps < size * size


def test_entry_survival_does_not_read_history_of_threads_without_entries(isolated_db):
    """Checkpoints of a thread with no indexed entry are never visited.

    Visiting one takes at least one SQLite step, so reading them would add 500.
    The window holds no checkpoint, so only history could reach them.
    """
    from api.audit_restart_holds import read_restart_holds

    unrelated = 500

    def lives_and_steps(db) -> tuple[dict, int]:
        steps = 0

        def count_step() -> int:
            nonlocal steps
            steps += 1
            return 0

        db.set_progress_handler(count_step, 1)
        rows = read_restart_holds(db, "steve", "p1", "2026-12-20T00:00:00", "2026-12-21T00:00:00", 101)
        db.set_progress_handler(None, 0)
        return {row["kind"]: row["entry_survival"] for row in rows}, steps

    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _add_installed_history(db, "agent-1", 3)
        db.execute(
            "INSERT INTO checkpoint_entry_search (thread_id,history_epoch,entry_id,revision,field,search_text,"
            "first_generation_order,last_generation_order) VALUES ('agent-1',0,1,1,'facts','x',1,3)"
        )
        lives, steps_before = lives_and_steps(db)
        _add_installed_history(db, "chat-1", unrelated)
        lives_after, steps_after = lives_and_steps(db)
    assert lives == lives_after
    assert lives["persistent_agent"] == {"count": 1, "median": 3, "p90": 3, "max": 3}
    assert steps_after < steps_before + unrelated


def test_entry_survival_stats_and_reviewed_at_age_buckets(isolated_db, monkeypatch):
    """entry_survival's distribution stats and every review-age bucket.

    entry_survival rows come from ``index_checkpoint_entries`` via each
    ``_install`` (the writer install itself calls); continuity entries come
    from ``continuity_store.add_entry`` and the review verdict's time from
    ``placement_marks.set_mark``. Only ``set_mark`` stamps a review time and
    it stamps now, so the older verdicts' ``reviewed_at`` is set with a direct
    UPDATE: no writer can set a past review time.
    """
    from infra import audit_reads
    from infra import continuity_store
    from infra.placement_marks import set_mark

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        # Lives of 5 and 1 on agent-1: entry 1 rides five of the thread's own
        # checkpoints, entry 2 only the first.
        entry = {"entry_id": 1, "field": "facts",
                 "body": {"statement": "long-lived"}, "revision": 1}
        lone = {"entry_id": 2, "field": "facts",
                "body": {"statement": "one checkpoint only"}, "revision": 1}
        _install(db, "agent-1", cid="cp-l1", continuity=[entry, lone])
        for i in range(2, 6):
            _install(db, "agent-1", cid=f"cp-l{i}", continuity=[entry])
        # A life of 20 on chat-1: one revision across 20 of its own checkpoints.
        chat_entry = {"entry_id": 1, "field": "facts",
                      "body": {"statement": "very long-lived"}, "revision": 1}
        for i in range(20):
            _install(db, "chat-1", cid=f"cp-v{i}", continuity=[chat_entry])
        # reviewed_at_age on worker-1: never reviewed, reviewed now, and three
        # older review times.
        refs = [{"kind": "message", "reference": "m-1"}]
        for i in range(2):
            continuity_store.add_entry(
                db, thread_id="worker-1", history_epoch=0, field="facts",
                body={"statement": f"never {i}", "source_refs": refs})
        reviewed = continuity_store.add_entry(
            db, thread_id="worker-1", history_epoch=0, field="facts",
            body={"statement": "reviewed now", "source_refs": refs})
        revision = db.execute(
            "SELECT revision FROM continuity_entries "
            "WHERE thread_id='worker-1' AND entry_id=?", (reviewed,),
        ).fetchone()[0]
        set_mark(db, thread_id="worker-1", history_epoch=0, entry_id=reviewed,
                 state="reaffirmed", revision=revision)
        for days, label in ((3, "1_to_7d"), (10, "7_to_30d"), (45, "over_30d")):
            entry_id = continuity_store.add_entry(
                db, thread_id="worker-1", history_epoch=0, field="facts",
                body={"statement": label, "source_refs": refs})
            db.execute(
                "UPDATE continuity_entries SET reviewed_at=? "
                "WHERE thread_id='worker-1' AND entry_id=?",
                ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),
                 entry_id))
        db.commit()
    rows = {row["kind"]: row for row in _read(isolated_db)["rows"]}
    # Lives [1, 5]: median (1+5)//2 = 3, p90 the larger, max 5.
    assert rows["persistent_agent"]["entry_survival"] == {
        "count": 2, "median": 3, "p90": 5, "max": 5}
    assert rows["other_chat"]["entry_survival"] == {
        "count": 1, "median": 20, "p90": 20, "max": 20}
    assert rows["temporary_worker"]["reviewed_at_age"] == {
        "never_reviewed": 2, "under_1d": 1, "1_to_7d": 1, "7_to_30d": 1, "over_30d": 1}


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
    # An unmeasured part reads null with its reason beside it, never 0.
    assert tools["tokens"]["total"] is None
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


def test_kept_messages_stop_at_first_later_timestamp(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-prefix", through_seq=100)
        for seq, created_at, content in (
            (101, "2026-12-10T00:03:00", "abcdefgh"),
            (102, "2026-12-10T00:06:00", "later"),
            (103, "2026-12-10T00:04:00", "backdated"),
            (104, "unparseable", "unknown"),
        ):
            db.execute(
                "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
                "VALUES (?,?,'user',?,?,?)",
                (f"m-prefix-{seq}", "agent-1", content, created_at, seq),
            )
        db.commit()
    row = next(r for r in _read(isolated_db)["rows"] if r["kind"] == "persistent_agent")
    kept = row["parts"]["kept_messages"]
    assert kept["bytes"]["total"] == 8
    assert kept["approx_tokens"]["total"] == 2
    assert kept.get("no_kept_messages", 0) == 0


def test_kept_messages_with_nothing_past_the_boundary_are_measured_zeros(
        isolated_db, monkeypatch):
    """A checkpoint whose boundary covered every stored message measures 0.

    Those zeros are measured values: median, p90 and total read 0 beside the
    ``no_kept_messages`` count. Null is for values never measured, which this
    is not.
    """
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        _install(db, "agent-1", cid="cp-quiet", through_seq=100)
        db.commit()
    row = next(r for r in _read(isolated_db)["rows"] if r["kind"] == "persistent_agent")
    kept = row["parts"]["kept_messages"]
    assert kept["bytes"]["total"] == 0
    assert kept["bytes"]["median"] == 0
    assert kept["bytes"]["p90"] == 0
    assert kept["approx_tokens"]["total"] == 0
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