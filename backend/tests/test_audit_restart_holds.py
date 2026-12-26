"""restart_holds: a restart's saved sizes per kind of thread, on installed checkpoints.

Fixtures build on the shared checkpoint-retrieval helpers so the checkpoint rows
are the ones capture and install actually leave, save their sizes the way the
background save does, and drive the metric through ``read_audit_metric`` with
the real readers map, the way the tool calls it.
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


def _save_all(db) -> None:
    """Save every installed checkpoint's sizes, as the background save does."""
    from core.checkpoint_sizes import measure_checkpoint
    from infra.checkpoint_sizes import save_sizes

    db.commit()
    for (cid,) in db.execute("SELECT id FROM checkpoints WHERE status='installed'").fetchall():
        save_sizes(cid, measure_checkpoint(db, cid))


def _install_at(db, thread_id: str, *, cid: str, at: str, **kwargs) -> None:
    _install(db, thread_id, cid=cid, **kwargs)
    db.execute("UPDATE checkpoints SET installed_at=? WHERE id=?", (at, cid))
    db.commit()


@pytest.fixture
def db(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    connection = sqlite3.connect(isolated_db)
    connection.row_factory = sqlite3.Row
    _seed_threads(connection)
    connection.commit()
    yield connection
    connection.close()


def _rows(db_path, **window) -> dict[str, dict]:
    return {row["kind"]: row for row in _read(db_path, **window)["rows"]}


def _named(row: dict, group: str, values: list) -> dict:
    return dict(zip(row["columns"][group], values, strict=True))


def _read(db_path, *, since: str = SINCE, until: str = UNTIL, readers=None):
    from infra import audit_reads
    from api.audit_metric_readers import READERS

    return audit_reads.read_audit_metric(
        "agent-1", "steve", "restart_holds", since=since, until=until,
        readers=readers if readers is not None else READERS,
    )


def test_each_part_per_kind(db, isolated_db):
    from core.checkpoint_render import CHECKPOINT_NARRATIVE_HEADER
    from core.checkpoint_snapshot_render import render_artifact_snapshot, render_plan_status_snapshot
    from core.continuity_render import render_continuity_entries

    entries = [{"entry_id": 1, "field": "active_constraints",
                "body": {"statement": "keep it read-only"}, "revision": 1}]
    artifact = json.dumps({"rows": [{"id": "a1", "title": "T", "integration": "i",
                                     "type": "t", "locator": "l", "owns": True}],
                           "omitted_count": 2})
    plan = json.dumps({"state": "active"})
    for thread_id, cid in (("agent-1", "cp-a"), ("worker-1", "cp-w"), ("chat-1", "cp-c")):
        _install(db, thread_id, cid=cid, continuity=entries, artifact=artifact, plan=plan,
                 source_harness="claude-code")
        for seq in (101, 102):
            db.execute(
                "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
                "VALUES (?,?,'user',?,'2026-12-10T00:03:00',?)",
                (f"m-{thread_id}-{seq}", thread_id, "y" * 40, seq))
        _save_all(db)
        _add_receipt(db, thread_id, seq=103, receipt={
            "tool_def_tokens": 777, "token_usage_available": True, "token_source": "measured"})
        _add_manifest_turn(db, thread_id, tokens=4321)

    result = _read(isolated_db)
    assert result["scope"] == "caller_user_and_project"
    assert {row["kind"] for row in result["rows"]} == {
        "persistent_agent", "temporary_worker", "other_chat"}
    expected = {
        "summary": CHECKPOINT_NARRATIVE_HEADER + "the story",
        "saved_entries": render_continuity_entries(json.dumps(entries)),
        "plan_status": render_plan_status_snapshot(plan),
        "files_list": render_artifact_snapshot(artifact),
        "kept_messages_stored": "y" * 80,
    }
    for row in result["rows"]:
        assert (row["checkpoints"], row["not_saved"], row["counts_from"]) == (1, 0, INSTALLED)
        assert row["latest"]["chats"] == 1
        for basis in (row["all"], row["latest"]):
            for part, rendered in expected.items():
                size = len(rendered.encode("utf-8"))
                assert basis["parts"][part] == [size, size, size, size // 4], part
            assert basis["counts"] == {
                "kept_messages": [2, 2, 2], "files_shown": [1, 1, 1], "files_left_out": [2, 2, 2]}
            assert basis["no_size"] == {}
        estimates = row["latest"]["estimates_not_from_checkpoint"]
        assert estimates["instructions"] == {
            "tokens": [4321] * 3, "chats_measured": 1, "not_measured": {}}
        assert estimates["tool_definitions"] == {
            "tokens": [777] * 3, "chats_measured": 1, "not_measured": {}}


def test_latest_uses_one_checkpoint_per_chat_and_all_uses_every_one(db, isolated_db):
    _install_at(db, "agent-1", cid="cp-1", at="2026-12-10T01:00:00", narrative="a" * 100)
    _install_at(db, "agent-1", cid="cp-2", at="2026-12-11T01:00:00", narrative="a" * 300)
    _save_all(db)
    row = _rows(isolated_db)["persistent_agent"]
    header = row["all"]["parts"]["summary"][2] - 400
    assert header == 2 * (row["latest"]["parts"]["summary"][2] - 300)
    assert (row["checkpoints"], row["latest"]["chats"]) == (2, 1)


def test_the_window_is_the_install_time(db, isolated_db):
    """Stored install times carry microseconds or none; both edges are read right."""
    for cid, at in (("cp-before", "2026-12-08T23:59:59.999999"), ("cp-first", "2026-12-09T00:00:00"),
                    ("cp-last", "2026-12-15T23:59:59.999999"), ("cp-after", "2026-12-16T00:00:00")):
        _install_at(db, "agent-1", cid=cid, at=at)
    _save_all(db)
    row = _rows(isolated_db)["persistent_agent"]
    assert row["checkpoints"] == 2
    assert row["counts_from"] == "2026-12-08T23:59:59.999999"


def test_parts_with_no_size_are_null_and_counted(db, isolated_db):
    from core.checkpoint_snapshot_render import CAPTURE_FAILED_JSON

    _install(db, "agent-1", cid="cp-null", artifact=CAPTURE_FAILED_JSON)
    db.execute("UPDATE checkpoints SET continuity_snapshot_json=NULL, raw_result=NULL WHERE id='cp-null'")
    _install(db, "worker-1", cid="cp-bad", artifact='{"rows":1}', plan="[]")
    db.execute("UPDATE checkpoints SET continuity_snapshot_json='{not json' WHERE id='cp-bad'")
    _save_all(db)
    rows = _rows(isolated_db)
    agent, worker = rows["persistent_agent"]["all"], rows["temporary_worker"]["all"]
    assert agent["no_size"] == {part: {"not_captured": 1} for part in (
        "summary", "saved_entries", "plan_status", "files_list")}
    assert worker["no_size"] == {part: {"unreadable": 1} for part in (
        "saved_entries", "plan_status", "files_list")}
    assert agent["parts"]["summary"] == worker["parts"]["saved_entries"] == [None] * 4
    assert agent["counts"]["files_shown"] == [None] * 3
    # Nothing was kept past the boundary: a measured zero, not a missing value.
    assert agent["parts"]["kept_messages_stored"] == [0, 0, 0, 0]


def test_entry_kinds_add_up_across_checkpoints(db, isolated_db):
    entry = {"entry_id": 1, "field": "facts", "body": {"statement": "long-lived"}, "revision": 1}
    lone = {"entry_id": 2, "field": "facts", "body": {"statement": "only once"}, "revision": 1}
    _install(db, "agent-1", cid="cp-1", continuity=[entry, lone])
    for index in range(2, 6):
        _install(db, "agent-1", cid=f"cp-{index}", continuity=[entry])
    db.execute("UPDATE continuity_entries SET updated_at='2026-12-01T00:00:00'")
    _save_all(db)
    row = _rows(isolated_db)["persistent_agent"]
    every = _named(row, "entries", row["all"]["entries"]["facts"])
    # Carried counts over the five checkpoints: 1 and 1, then 2, 3, 4, 5.
    assert (every["count"], every["never_reviewed"], every["under_14d"]) == (6, 6, 6)
    assert (every["carried_median"], every["carried_p90"], every["carried_max"]) == (2, 5, 5)
    latest = _named(row, "entries", row["latest"]["entries"]["facts"])
    assert (latest["count"], latest["carried_median"], latest["carried_max"]) == (1, 5, 5)
    assert latest["bytes"] == latest["under_14d_bytes"] > 0


def test_a_checkpoint_without_a_row_is_not_saved_never_zero(db, isolated_db):
    """CORSIA stopped between the install and the save: the row is missing for good."""
    _install_at(db, "agent-1", cid="cp-old", at="2026-12-01T00:00:00")
    _install_at(db, "agent-1", cid="cp-saved", at="2026-12-10T00:00:00", narrative="n" * 50)
    _save_all(db)
    _install_at(db, "agent-1", cid="cp-lost", at="2026-12-11T00:00:00")
    _install_at(db, "worker-1", cid="cp-lost-too", at="2026-12-11T00:00:00")
    _install_at(db, "chat-1", cid="cp-failed", at="2026-12-11T00:00:00")
    db.execute("UPDATE checkpoints SET status='failed' WHERE id='cp-failed'")
    _install_at(db, "chat-1", cid="cp-later", at="2026-12-20T00:00:00")
    _install_at(db, "foreign-user", cid="cp-foreign", at="2026-12-11T00:00:00")
    rows = _rows(isolated_db)
    assert {kind: (row["checkpoints"], row["not_saved"]) for kind, row in rows.items()} == {
        "persistent_agent": (1, 1), "temporary_worker": (0, 1), "other_chat": (0, 0)}
    assert rows["persistent_agent"]["all"]["parts"]["summary"][0] > 50
    assert "all" not in rows["temporary_worker"]


def test_checkpoints_from_before_the_first_save_are_not_called_unsaved(db, isolated_db):
    _install_at(db, "agent-1", cid="cp-before", at="2026-12-10T00:00:00")
    assert _rows(isolated_db)["persistent_agent"] == {
        "kind": "persistent_agent", "checkpoints": 0, "not_saved": None, "counts_from": None}
    _install_at(db, "agent-1", cid="cp-first", at="2026-12-11T00:00:00")
    db.execute("INSERT INTO checkpoint_sizes SELECT generation_order,thread_id,installed_at,"
               """'{"v":1,"summary":5,"plan":1,"files":"not_captured","kept":[0,0],"entries":{},"headings":0}' """
               "FROM checkpoints WHERE id='cp-first'")
    db.commit()
    row = _rows(isolated_db)["persistent_agent"]
    assert (row["checkpoints"], row["not_saved"], row["counts_from"]) == (1, 0, "2026-12-11T00:00:00")


def _save_one(db, cid: str) -> None:
    from core.checkpoint_sizes import measure_checkpoint
    from infra.checkpoint_sizes import save_sizes

    db.commit()
    assert save_sizes(cid, measure_checkpoint(db, cid))


def test_installs_before_the_first_save_are_not_counted_whatever_their_number(db, isolated_db):
    """The first one saved can carry a lower number than checkpoints installed before it."""
    _install_at(db, "agent-1", cid="cp-first-saved", at="2026-12-11T00:00:00")
    _install_at(db, "worker-1", cid="cp-before-1", at="2026-12-10T00:00:00")
    _install_at(db, "chat-1", cid="cp-before-2", at="2026-12-10T12:00:00")
    _install_at(db, "chat-1", cid="cp-after", at="2026-12-12T00:00:00")
    _save_one(db, "cp-first-saved")
    assert {kind: row["not_saved"] for kind, row in _rows(isolated_db).items()} == {
        "persistent_agent": 0, "temporary_worker": 0, "other_chat": 1}


def test_an_unsaved_checkpoint_that_ran_for_days_is_still_counted(db, isolated_db):
    """It is numbered long before the window and installs inside it, with no saved size."""
    _install_at(db, "agent-1", cid="cp-first", at="2026-11-20T00:00:00")
    _install_at(db, "worker-1", cid="cp-older", at="2026-11-21T00:00:00")
    _install_at(db, "worker-1", cid="cp-slow", at="2026-12-10T00:00:00")
    for day in range(1, 9):
        _install_at(db, "agent-1", cid=f"cp-{day}", at=f"2026-12-0{day}T00:00:00")
        _save_one(db, f"cp-{day}")
    _save_one(db, "cp-first")
    rows = _rows(isolated_db)
    assert (rows["temporary_worker"]["not_saved"], rows["persistent_agent"]["not_saved"]) == (1, 0)


def _seed_plain_checkpoints(db, thread_id: str, count: int) -> None:
    for index in range(count):
        _install(db, thread_id, cid=f"{thread_id}-{index}")


def test_the_report_never_reads_a_checkpoints_text(db, isolated_db):
    """Sizes come from the saved rows: every large column is refused to the read."""
    from api.audit_restart_holds import read_restart_holds

    _seed_plain_checkpoints(db, "agent-1", 3)
    _save_all(db)
    _install(db, "agent-1", cid="cp-unsaved")
    large = {"raw_result", "continuity_snapshot_json", "continuity_base_snapshot_json",
             "artifact_snapshot_json", "plan_status_snapshot_json"}

    def refuse(action, table, column, *_):
        reads_text = action == sqlite3.SQLITE_READ and table == "checkpoints" and column in large
        return sqlite3.SQLITE_DENY if reads_text else sqlite3.SQLITE_OK

    db.set_authorizer(refuse)
    try:
        rows = read_restart_holds(db, "steve", "p1", "2026-12-09T00:00:00+00:00",
                                  "2026-12-16T00:00:00+00:00", 51)
        with pytest.raises(sqlite3.DatabaseError, match="prohibited"):
            db.execute("SELECT raw_result FROM checkpoints").fetchall()
    finally:
        db.set_authorizer(None)
    agent = next(row for row in rows if row["kind"] == "persistent_agent")
    assert (agent["checkpoints"], agent["not_saved"]) == (3, 1)


def test_statements_are_index_led(db):
    """The window goes through the install-time index; the unsaved count stays in two indexes."""
    import api.audit_restart_holds as module

    def plan(sql: str, args: tuple) -> str:
        return "; ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, args))

    assert "USING INDEX checkpoint_sizes_installed" in plan(module._SAVED_SQL, ("a", "b"))
    unsaved = plan(module._NOT_SAVED_SQL, ("[]", 1, "a", "b"))
    assert "SEARCH c USING COVERING INDEX checkpoints_listing (thread_id=? AND generation_order>?)" in unsaved
    assert "SEARCH b USING COVERING INDEX checkpoints_listing (thread_id=? AND generation_order<?)" in unsaved
    assert "SEARCH c USING INTEGER PRIMARY KEY" in unsaved
    assert "SCAN c" not in unsaved


def test_other_users_and_projects_are_excluded(db, isolated_db):
    for thread_id, cid in (("foreign-user", "cp-f"), ("other-proj", "cp-o")):
        _install(db, thread_id, cid=cid, narrative="FOREIGN SECRET" * 100)
    _save_all(db)
    result = _read(isolated_db)
    assert all(row["checkpoints"] == row["not_saved"] == 0 for row in result["rows"])
    dumped = json.dumps(result)
    assert "FOREIGN SECRET" not in dumped
    assert "foreign-user" not in dumped and "other-proj" not in dumped


def test_seven_day_window_is_enforced(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with pytest.raises(audit_reads.AuditReadError) as refused:
        _read(isolated_db, since="2026-12-01T00:00:00Z", until="2026-12-09T00:00:01Z")
    assert refused.value.category == "invalid_window"


def test_a_full_answer_stays_under_the_byte_limit(db, isolated_db):
    """Every kind of thread, every kind of entry, every reason, and numbers of busy-week size."""
    from core.continuity_types import ENTRY_FIELDS
    from infra import audit_reads
    from infra.checkpoint_sizes import KindSizes, pack

    kind = KindSizes(9_999, 99_999_999, 9_999, [9_999, 99_999_999] * 4, [9_999] * 3)
    full = pack({"summary": 999_999_999, "plan": 999_999_999, "files": [999_999_999, 99_999, 99_999],
                 "kept": [99_999, 999_999_999], "entries": dict.fromkeys(ENTRY_FIELDS, kind),
                 "headings": 999})
    bare = pack({"summary": "not_captured", "plan": "unreadable", "files": "not_captured",
                 "kept": [0, 0], "entries": "unreadable", "headings": 0})
    for thread_id in ("agent-1", "worker-1", "chat-1"):
        for index, sizes in enumerate((full, bare, full)):
            cid = f"{thread_id}-{index}"
            _install(db, thread_id, cid=cid)
            db.execute("INSERT INTO checkpoint_sizes SELECT generation_order,thread_id,installed_at,? "
                       "FROM checkpoints WHERE id=?", (sizes, cid))
        db.commit()
    result = _read(isolated_db)
    size = len(json.dumps(result, separators=(",", ":")).encode("utf-8"))
    assert all(len(row["all"]["entries"]) == len(ENTRY_FIELDS) for row in result["rows"])
    assert size <= audit_reads.MAX_BYTES


def test_a_chat_with_no_turn_since_its_latest_checkpoint_is_counted_as_that(db, isolated_db):
    """Never 0, and never answered from the older checkpoint, which has both values."""
    _install_at(db, "agent-1", cid="cp-1", at="2026-12-10T00:00:00", source_harness="codex")
    _add_manifest_turn(db, "agent-1", tokens=77, started_at="2026-12-10T01:00:00")
    _add_receipt(db, "agent-1", seq=101, receipt={
        "tool_def_tokens": 42, "token_usage_available": True, "token_source": "measured"})
    _install_at(db, "agent-1", cid="cp-2", at="2026-12-10T02:00:00", through_seq=101,
                source_harness="codex")
    _install(db, "chat-1", cid="cp-native", source_harness="native")
    _save_all(db)
    rows = _rows(isolated_db)
    estimates = rows["persistent_agent"]["latest"]["estimates_not_from_checkpoint"]
    assert estimates == {
        "instructions": {"tokens": [None] * 3, "chats_measured": 0, "not_measured": {"no_turn_since": 1}},
        "tool_definitions": {"tokens": [None] * 3, "chats_measured": 0,
                             "not_measured": {"no_finished_turn_since": 1}}}
    native = rows["other_chat"]["latest"]["estimates_not_from_checkpoint"]["tool_definitions"]
    assert native["not_measured"] == {"native_unmeasured": 1}


@pytest.mark.asyncio
async def test_tool_execute_returns_per_kind_rows(db):
    from tools.audit_reads import AuditReadTool

    _install(db, "agent-1", cid="cp-tool")
    _install(db, "chat-1", cid="cp-tool-chat")
    _save_all(db)
    result = json.loads(await AuditReadTool().execute(
        metric="restart_holds", since=SINCE, until=UNTIL, _thread_id="agent-1"))
    assert result["metric"] == "restart_holds"
    assert result["scope"] == "caller_user_and_project"
    assert {row["kind"]: row["checkpoints"] for row in result["rows"]} == {
        "persistent_agent": 1, "temporary_worker": 0, "other_chat": 1}
