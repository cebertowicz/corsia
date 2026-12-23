"""restart_holds read in short pieces: same answer, one report at a time, and every way it ends."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta

import pytest

from tests.test_audit_restart_holds import (
    SINCE, UNTIL, _add_manifest_turn, _add_receipt, _install, _read, _seed_threads,
)

ENTRY = {"entry_id": 1, "field": "facts", "body": {"statement": "s"}, "revision": 1}


@pytest.fixture
def seeded(isolated_db, monkeypatch):
    """Three kinds of thread, with every part of the report measurable somewhere."""
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.row_factory = sqlite3.Row
        _seed_threads(db)
        plan = json.dumps({"state": "active"})
        for thread_id in ("agent-1", "worker-1", "chat-1"):
            for turn in range(3):
                _install(db, thread_id, cid=f"cp-{thread_id}-{turn}", narrative="n" * (turn + 1) * 40,
                         continuity=[ENTRY, {**ENTRY, "entry_id": turn + 2}], plan=plan,
                         source_harness="codex")
            _add_messages(db, thread_id, 4)
        _add_manifest_turn(db, "agent-1", tokens=77)
        _add_receipt(db, "agent-1", seq=200, receipt={
            "token_usage_available": True, "token_source": "measured", "tool_def_tokens": 42})
        db.commit()
    return isolated_db


def _add_messages(db, thread_id: str, count: int) -> None:
    db.executemany(
        "INSERT INTO messages (id,thread_id,role,content,created_at,seq) VALUES (?,?,'user',?,?,?)",
        [(f"kept-{thread_id}-{i}", thread_id, "k" * (i + 1), "2026-12-10T00:03:00", 101 + i)
         for i in range(count)])


async def _report() -> dict:
    from api.audit_restart_report import read_restart_report

    return await read_restart_report("agent-1", "steve", since=SINCE, until=UNTIL)


def _cut_after_every_row(monkeypatch) -> None:
    from api import audit_restart_holds

    monkeypatch.setattr(audit_restart_holds, "PIECE_SECONDS", -1.0)


def _events(monkeypatch) -> list[tuple[str, dict]]:
    from infra import audit_reads

    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(audit_reads, "emit_product_event",
                        lambda _category, action, *, properties: seen.append((action, dict(properties))))
    return seen


@pytest.mark.asyncio
async def test_pieces_cut_after_every_row_give_the_one_read_answer(seeded, monkeypatch):
    whole = _read(seeded)
    events = _events(monkeypatch)
    _cut_after_every_row(monkeypatch)
    assert await _report() == whole
    assert {row["checkpoints"] for row in whole["rows"]} == {3}
    # One event for the report, however many pieces it took.
    [(action, properties)] = events
    assert action == "succeeded"
    assert properties["metric"] == "restart_holds"
    assert properties["pieces"] > 9 * 4
    assert properties["read_ms"] >= properties["longest_piece_ms"] >= 0


@pytest.mark.asyncio
async def test_a_report_longer_than_one_read_may_last_finishes(seeded, monkeypatch):
    """The kept messages alone take at least 1.35 s to read, against a 1 s limit on each read."""
    from infra import audit_reads
    from tools.audit_reads import AuditReadTool

    with sqlite3.connect(seeded) as db:
        db.execute("DELETE FROM messages WHERE thread_id='chat-1'")
        _add_messages(db, "chat-1", 45)
    register = audit_reads._register_functions

    def slow_length(value) -> int:
        time.sleep(0.005)
        return len(value)

    def register_slow(db) -> None:
        register(db)
        db.create_function("length", 1, slow_length, deterministic=True)  # indexes name length()

    monkeypatch.setattr(audit_reads, "_register_functions", register_slow)
    monkeypatch.setattr(audit_reads, "TIMEOUT_SECONDS", 1.0)
    result = json.loads(await AuditReadTool().execute(
        metric="restart_holds", since=SINCE, until=UNTIL, _thread_id="agent-1"))
    assert "error" not in result, result
    chat = next(row for row in result["rows"] if row["kind"] == "other_chat")
    assert chat["parts"]["kept_messages"]["approx_tokens"]["total"] == 3 * (45 * 46 // 2 // 4)


@pytest.mark.asyncio
async def test_a_second_report_waits_for_the_first(seeded, monkeypatch):
    from api.audit_restart_holds import RestartHolds

    _cut_after_every_row(monkeypatch)
    order: list[int] = []
    advance = RestartHolds.advance

    def recorded(self, *args):
        order.append(id(self))
        return advance(self, *args)

    monkeypatch.setattr(RestartHolds, "advance", recorded)
    first, second = await asyncio.gather(_report(), _report())
    assert first == second
    switches = sum(1 for a, b in zip(order, order[1:]) if a != b)
    assert len(set(order)) == 2 and switches == 1


@pytest.mark.asyncio
async def test_a_bad_window_is_refused_without_waiting_for_the_running_report(seeded):
    from api import audit_restart_report
    from infra.audit_reads import AuditReadError

    async with audit_restart_report._one_at_a_time:
        with pytest.raises(AuditReadError) as refused:
            await asyncio.wait_for(audit_restart_report.read_restart_report(
                "agent-1", "steve", since=UNTIL, until=SINCE), timeout=10)
    assert refused.value.category == "invalid_window"


@pytest.mark.asyncio
async def test_a_restart_ends_the_report_between_pieces(seeded, monkeypatch):
    from api import audit_restart_report
    from infra.audit_reads import AuditReadError

    events = _events(monkeypatch)
    _cut_after_every_row(monkeypatch)
    monkeypatch.setattr(audit_restart_report, "is_draining", lambda: True)
    with pytest.raises(AuditReadError) as refused:
        await _report()
    assert refused.value.category == "restarting"
    assert not audit_restart_report._one_at_a_time.locked()
    [(action, properties)] = events
    assert (action, properties["category"], properties["pieces"]) == ("denied", "restarting", 1)


@pytest.mark.asyncio
async def test_a_cancelled_report_lets_the_next_one_run(seeded, monkeypatch):
    import threading

    from api import audit_restart_report
    from api.audit_restart_holds import RestartHolds

    started, go_on = threading.Event(), threading.Event()
    advance = RestartHolds.advance

    def held(self, *args):
        started.set()
        go_on.wait(10)
        return advance(self, *args)

    monkeypatch.setattr(RestartHolds, "advance", held)
    report = asyncio.create_task(_report())
    assert await asyncio.to_thread(started.wait, 10)
    report.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await report
    assert not audit_restart_report._one_at_a_time.locked()
    assert (await _report())["rows"]


def test_ages_are_taken_at_the_start_however_long_the_report_runs(seeded):
    """An entry that turns one day old while the report runs stays in the bucket it started in."""
    from api.audit_restart_holds import RestartHolds

    report = RestartHolds()
    turns_a_day_old = datetime.fromisoformat(report.now) - timedelta(days=1) + timedelta(seconds=0.2)
    with sqlite3.connect(seeded) as db:
        db.row_factory = sqlite3.Row
        db.execute("UPDATE continuity_entries SET reviewed_at=? WHERE thread_id='chat-1' AND entry_id=1",
                   (turns_a_day_old.isoformat(),))
        time.sleep(0.4)
        while not report.done:
            rows = report.advance(db, "steve", "p1", SINCE, UNTIL, 51)
    chat = next(row for row in rows if row["kind"] == "other_chat")
    assert chat["reviewed_at_age"] == {"never_reviewed": 3, "under_1d": 1}


@pytest.mark.asyncio
async def test_a_thread_deleted_while_reading_is_left_out_and_said_so(seeded, monkeypatch):
    from api.audit_restart_holds import RestartHolds
    from infra.checkpoint_entry_index import delete_thread_checkpoints

    _cut_after_every_row(monkeypatch)
    advance = RestartHolds.advance
    deleted = False

    def delete_midway(self, *args):
        nonlocal deleted
        # chat-1's first checkpoint is half measured: its kept messages are being counted.
        if not deleted and self.tail is not None and self.reading == "chat-1":
            deleted = True
            with sqlite3.connect(seeded) as db:
                db.row_factory = sqlite3.Row
                db.execute("DELETE FROM messages WHERE thread_id='chat-1'")
                delete_thread_checkpoints(db, "chat-1")
                db.execute("DELETE FROM continuity_entries WHERE thread_id='chat-1'")
                db.execute("DELETE FROM threads WHERE id='chat-1'")
        return advance(self, *args)

    monkeypatch.setattr(RestartHolds, "advance", delete_midway)
    rows = {row["kind"]: row for row in (await _report())["rows"]}
    assert deleted
    chat = rows["other_chat"]
    assert chat["checkpoints"] == 0 and chat["parts"]["summary"]["bytes"]["total"] is None
    assert chat["parts"]["kept_messages"]["bytes"]["total"] is None
    assert chat["threads_gone_while_reading"] == 1
    assert rows["persistent_agent"]["checkpoints"] == 3
    assert "threads_gone_while_reading" not in rows["persistent_agent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stalls, answers", [(1, True), (2, False)])
async def test_a_piece_that_gets_nowhere_is_tried_once_more(seeded, monkeypatch, stalls, answers):
    from api.audit_restart_holds import RestartHolds
    from infra.audit_reads import AuditReadError

    left = stalls
    advance = RestartHolds.advance

    def stalled(self, *args):
        nonlocal left
        if left:
            left -= 1
            raise sqlite3.OperationalError("interrupted")
        return advance(self, *args)

    monkeypatch.setattr(RestartHolds, "advance", stalled)
    if answers:
        assert (await _report())["rows"]
        return
    with pytest.raises(AuditReadError) as refused:
        await _report()
    assert refused.value.category == "timeout"
    assert "narrow the window" not in refused.value.detail


@pytest.mark.asyncio
async def test_a_caller_moved_to_another_project_is_refused(seeded, monkeypatch):
    """The rest of the report would otherwise come from the new project."""
    from api.audit_restart_holds import RestartHolds
    from infra.audit_reads import AuditReadError

    _cut_after_every_row(monkeypatch)
    advance = RestartHolds.advance

    def move_after_first_piece(self, *args):
        rows = advance(self, *args)
        with sqlite3.connect(seeded) as db:
            db.execute("UPDATE threads SET project_id='p2' WHERE id='agent-1'")
        return rows

    monkeypatch.setattr(RestartHolds, "advance", move_after_first_piece)
    with pytest.raises(AuditReadError) as refused:
        await _report()
    assert refused.value.category == "scope_denied"


def test_the_http_route_reads_in_pieces_too(seeded, monkeypatch):
    from auth_fixtures import OWNER_TOKEN
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import audit_restart_report
    from api.audit_reads import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    def get():
        return client.get("/api/audit/threads/agent-1/metrics/restart_holds",
                          params={"since": SINCE, "until": UNTIL},
                          headers={"Authorization": f"Bearer {OWNER_TOKEN}"})

    whole = get()
    assert whole.status_code == 200 and len(whole.json()["rows"]) == 3
    _cut_after_every_row(monkeypatch)
    monkeypatch.setattr(audit_restart_report, "is_draining", lambda: True)
    stopped = get()
    assert stopped.status_code == 503
    assert stopped.json()["detail"]["category"] == "restarting"
