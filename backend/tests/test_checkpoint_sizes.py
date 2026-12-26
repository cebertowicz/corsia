"""Saving an installed checkpoint's sizes: what is counted, when, and what a failure leaves."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from core import checkpoint_sizes
from core.continuity_render import render_continuity_entries
from core.continuity_types import ENTRY_FIELDS
from infra.checkpoint_sizes import AGE_BANDS, save_sizes, unpack
from tests.checkpoint_retrieval_fixtures import _install_checkpoint
from tests.test_audit_restart_holds import _leave_unsaved, _seed_threads
from tests.test_checkpoint_store import _capture, _db, _request, _seed_thread

INSTALLED = "2026-12-10T00:05:01.250000"


@pytest.fixture
def db(isolated_db):
    connection = sqlite3.connect(isolated_db)
    connection.row_factory = sqlite3.Row
    _seed_threads(connection)
    connection.commit()
    yield connection
    connection.close()


def _entry(entry_id: int, field: str = "facts", text: str = "one", revision: int = 1) -> dict:
    return {"entry_id": entry_id, "field": field, "body": {"statement": text}, "revision": revision}


def _install(db, cid: str, entries=(), *, thread_id: str = "agent-1", epoch: int = 0) -> str:
    _install_checkpoint(db, thread_id=thread_id, narrative="the story", continuity=list(entries),
                        checkpoint_id=cid, history_epoch=epoch)
    db.execute("UPDATE checkpoints SET installed_at=? WHERE id=?", (INSTALLED, cid))
    _leave_unsaved(db, cid)
    return cid


def _measured(db, cid: str) -> dict:
    return unpack(checkpoint_sizes.measure_checkpoint(db, cid))


def _saved_ids(db) -> list[str]:
    return [cid for (cid,) in db.execute(
        "SELECT c.id FROM checkpoint_sizes s JOIN checkpoints c USING(generation_order) "
        "WHERE s.sizes_json IS NOT NULL ORDER BY 1")]


def _bands(kind) -> dict[str, tuple[int, int]]:
    return {name: (kind.bands[2 * i], kind.bands[2 * i + 1]) for i, name in enumerate(AGE_BANDS)}


def test_entries_and_headings_add_up_to_the_rendered_block(db):
    """Every kind of entry, non-ASCII text, line breaks, sources and a cut index line."""
    entries = []
    for index, field in enumerate(ENTRY_FIELDS, start=1):
        entries.append(_entry(index, field, f"é✓ {field}\nsecond line " + "z" * 200))
        entries[-1]["body"]["source_refs"] = [{"kind": "message", "reference": "m-1"}]
        entries.append(_entry(index + 100, field, "short"))
    cid = _install(db, "cp-1", entries)
    sizes = _measured(db, cid)
    whole = render_continuity_entries(json.dumps(entries))
    assert set(sizes["entries"]) == set(ENTRY_FIELDS)
    assert sizes["headings"] + sum(k.bytes for k in sizes["entries"].values()) == len(whole.encode("utf-8"))
    for kind in sizes["entries"].values():
        assert kind.held == 2 == sum(count for count, _ in _bands(kind).values())
        assert kind.bytes == sum(size for _, size in _bands(kind).values())


def test_a_checkpoint_with_no_entries_measures_zero(db):
    sizes = _measured(db, _install(db, "cp-1"))
    assert (sizes["entries"], sizes["headings"]) == ({}, 0)


def test_the_stored_text_holds_no_words_and_no_ids(db):
    cid = _install(db, "cp-1", [_entry(987654, text="PRIVATE WORDS")])
    stored = checkpoint_sizes.measure_checkpoint(db, cid)
    assert "PRIVATE" not in stored and "story" not in stored and "987654" not in stored


def test_carried_counts_the_entrys_own_checkpoints_across_edits(db):
    """An edit keeps the count, other chats' checkpoints and other epochs don't add to it."""
    _install(db, "old-epoch", [_entry(1)], epoch=1)
    _install(db, "cp-1", [_entry(1)])
    _install(db, "other", [_entry(1)], thread_id="chat-1")
    _install(db, "cp-2", [_entry(1, revision=2), _entry(2)])
    cid = _install(db, "cp-3", [_entry(1, revision=3), _entry(2)])
    assert _measured(db, cid)["entries"]["facts"].carried == [2, 3]
    # A later checkpoint does not change what this one had carried.
    _install(db, "cp-4", [_entry(1, revision=3)])
    assert _measured(db, cid)["entries"]["facts"].carried == [2, 3]


@pytest.mark.parametrize(("updated", "reviewed", "band", "never"), [
    ("2026-12-10T00:00:00", None, "under_14d", 1),
    ("2026-11-01T00:00:00", "2026-12-09T00:00:00", "under_14d", 0),
    ("2026-12-09T00:00:00", "2026-10-01T00:00:00", "under_14d", 0),
    ("2026-11-26T00:05:01.250000", None, "14_to_30d", 1),
    ("2026-11-26T00:05:01.250001", None, "under_14d", 1),
    ("2026-11-10T00:05:01.250000", None, "over_30d", 1),
    ("2026-10-01T00:00:00+00:00", "2026-11-01T00:00:00", "over_30d", 0),
    ("2026-12-10T00:06:00", None, "under_14d", 1),
])
def test_age_is_since_the_later_of_change_and_review(db, updated, reviewed, band, never):
    cid = _install(db, "cp-1", [_entry(1)])
    db.execute("UPDATE continuity_entries SET updated_at=?, reviewed_at=?", (updated, reviewed))
    kind = _measured(db, cid)["entries"]["facts"]
    assert _bands(kind)[band] == (1, kind.bytes)
    assert kind.never_reviewed == never


@pytest.mark.parametrize("change", [
    "UPDATE continuity_entries SET revision=2",
    "UPDATE continuity_entries SET state='retired', retired_reason='done'",
    "DELETE FROM continuity_entries",
])
def test_an_entry_changed_since_the_install_has_an_unknown_age(db, change):
    cid = _install(db, "cp-1", [_entry(1)])
    db.execute(change)
    kind = _measured(db, cid)["entries"]["facts"]
    assert _bands(kind)["age_unknown"] == (1, kind.bytes)
    assert kind.never_reviewed == 0


def test_kept_messages_stop_at_the_first_one_created_after_the_install(db):
    cid = _install(db, "cp-1")
    for seq, at, content in (
        (99, "2026-12-10T00:00:00", "covered"), (101, "2026-12-10T00:03:00", "é" * 4),
        (102, "unparseable", "unknown"), (103, "2026-12-10T00:06:00", "later"),
        (104, "2026-12-10T00:04:00", "backdated"),
    ):
        db.execute("INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
                   "VALUES (?,'agent-1','user',?,?,?)", (f"m-{seq}", content, at, seq))
    assert _measured(db, cid)["kept"] == (2, 8 + 7)


def test_the_first_save_fills_the_row_and_a_second_keeps_it(db):
    cid = _install(db, "cp-1")
    sizes = checkpoint_sizes.measure_checkpoint(db, cid)
    assert save_sizes(cid, sizes) is True
    assert save_sizes(cid, '{"other":1}') is False  # announced twice
    assert [tuple(row) for row in db.execute("SELECT thread_id,installed_at,sizes_json FROM checkpoint_sizes")] == [
        ("agent-1", INSTALLED, sizes)]


def _size_rows(db) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "SELECT s.generation_order,s.thread_id,s.installed_at,s.sizes_json,c.status FROM checkpoint_sizes s "
        "LEFT JOIN checkpoints c USING(generation_order)")]


@pytest.fixture
def captured():
    """A real checkpoint, captured and ready to install."""
    from infra.checkpoints import create_running

    db = _db()
    _seed_thread(db, "thread-1")
    record = create_running(_request("thread-1", "cp-real"), db=db)
    _capture(db, record.id)
    yield db, record
    db.close()


def test_a_real_install_adds_its_row_without_sizes(captured):
    from infra.checkpoints import install

    db, record = captured
    assert _size_rows(db) == []
    install(record.id, installed_at="t3", db=db)
    assert _size_rows(db) == [(record.generation_order, "thread-1", "t3", None, "installed")]


def test_an_install_that_rolls_back_leaves_no_row(captured, monkeypatch):
    from infra import checkpoint_receipts
    from infra.checkpoints import install

    db, record = captured
    seen: list[list[tuple]] = []

    def fail(*_args, **_kwargs):
        seen.append(_size_rows(db))
        raise RuntimeError("receipt failed")

    monkeypatch.setattr(checkpoint_receipts, "record_install_receipt", fail)
    with pytest.raises(RuntimeError, match="receipt failed"):
        install(record.id, installed_at="t3", db=db)
    assert len(seen[0]) == 1 and _size_rows(db) == []  # it was there, and went with the install


def test_an_install_given_back_because_the_plan_moved_leaves_no_row(captured, monkeypatch):
    from infra import checkpoint_install_preflight, checkpoint_snapshots, checkpoints

    db, record = captured
    monkeypatch.setattr(checkpoint_install_preflight, "_plan_status_view", lambda *_: ("{}", (1,)))
    monkeypatch.setattr(checkpoint_snapshots, "plan_status_moved", lambda *_: True)
    assert checkpoints._install_prepared(
        record.id, installed_at="t3", db=db, give_back_if_plan_moved=True) is None
    assert _size_rows(db) == []


def test_an_overtaken_checkpoint_gets_no_row(captured):
    from infra.checkpoints import install

    db, record = captured
    db.execute("UPDATE threads SET history_epoch=1 WHERE id='thread-1'")
    db.commit()
    assert install(record.id, installed_at="t3", db=db).status == "overtaken"
    assert _size_rows(db) == []


def test_a_chat_deleted_during_the_save_leaves_no_row(db):
    from infra.checkpoint_entry_index import delete_thread_checkpoints

    cid = _install(db, "cp-1", [_entry(1)])
    _install(db, "cp-other", thread_id="chat-1")
    sizes = checkpoint_sizes.measure_checkpoint(db, cid)
    save_sizes("cp-other", checkpoint_sizes.measure_checkpoint(db, "cp-other"))
    delete_thread_checkpoints(db, "agent-1")
    db.commit()
    assert save_sizes(cid, sizes) is False
    assert _saved_ids(db) == ["cp-other"]
    delete_thread_checkpoints(db, "chat-1")
    assert db.execute("SELECT count(*) FROM checkpoint_sizes").fetchone()[0] == 0


async def _settle() -> None:
    task = checkpoint_sizes._task
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), 10)


@pytest.fixture
def quiet_completion(monkeypatch):
    """Announce an install for real, with its broadcast, placement and wake recorded instead."""
    from core import placement_worker
    from infra import send_broadcast, state, thread_execution

    calls: list[str] = []

    async def broadcast(*_):
        calls.append("receipt")

    async def drive(thread_id):
        calls.append(f"wake {thread_id}")

    monkeypatch.setattr(send_broadcast, "broadcast_message_rows", broadcast)
    monkeypatch.setattr(state, "broadcast_to_thread", lambda *_: None)
    monkeypatch.setattr(thread_execution, "drive_thread", drive)
    monkeypatch.setattr(placement_worker, "poke", lambda: calls.append("placement"))
    return calls


async def _announce(cid: str) -> None:
    from core import checkpoint_runtime

    await checkpoint_runtime._notify_completion(await checkpoint_runtime._read(cid))
    await asyncio.gather(*checkpoint_runtime._wakes)


@pytest.mark.asyncio
async def test_an_install_is_saved_whether_or_not_a_turn_ever_adopts_it(db, quiet_completion):
    """No turn runs here at all: the save follows the install, not the first use."""
    _install(db, "cp-1", [_entry(1)])
    await _announce("cp-1")
    await _settle()
    assert _saved_ids(db) == ["cp-1"]


@pytest.mark.asyncio
async def test_only_an_installed_checkpoint_is_saved(db, quiet_completion, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(checkpoint_sizes, "start_save", started.append)
    _install(db, "cp-1")
    db.execute("UPDATE checkpoints SET status='cancelled' WHERE id='cp-1'")
    db.commit()
    await _announce("cp-1")
    assert started == [] and quiet_completion == ["wake agent-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["measure_checkpoint", "save_sizes"])
async def test_a_failed_save_is_logged_and_touches_nothing_else(db, quiet_completion, monkeypatch, step):
    from loguru import logger

    real = getattr(checkpoint_sizes, step)

    def fail_first(*args):
        if "cp-1" in args:
            raise RuntimeError("no room")
        return real(*args)

    monkeypatch.setattr(checkpoint_sizes, step, fail_first)
    _install(db, "cp-1")
    _install(db, "cp-2", thread_id="chat-1")
    before = tuple(db.execute("SELECT * FROM checkpoints WHERE id='cp-1'").fetchone())
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="ERROR")
    try:
        await _announce("cp-1")
        await _announce("cp-2")
        await _settle()
    finally:
        logger.remove(sink)
    assert quiet_completion == ["receipt", "placement", "wake agent-1", "receipt", "placement", "wake chat-1"]
    assert tuple(db.execute("SELECT * FROM checkpoints WHERE id='cp-1'").fetchone()) == before
    assert any("checkpoint sizes not saved: cp-1" in line for line in logged)
    assert _saved_ids(db) == ["cp-2"]  # the next one is still saved
    assert [row[3] is None for row in _size_rows(db)] == [True, False]  # the failed one stays, without sizes


@pytest.mark.asyncio
async def test_the_install_does_not_wait_and_shutdown_leaves_the_rest_unsaved(db, quiet_completion, monkeypatch):
    import threading

    from infra import background_tasks

    began, release = threading.Event(), threading.Event()
    real = checkpoint_sizes.measure_checkpoint

    def slow(connection, cid):
        began.set()
        assert release.wait(10)
        return real(connection, cid)

    monkeypatch.setattr(checkpoint_sizes, "measure_checkpoint", slow)
    _install(db, "cp-1")
    _install(db, "cp-2", thread_id="chat-1")
    await _announce("cp-1")
    await _announce("cp-2")
    assert quiet_completion.count("placement") == 2  # both announced while the first save is held
    assert await asyncio.to_thread(began.wait, 10)
    stopping = asyncio.create_task(background_tasks.drain())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(stopping, 10)
    assert _saved_ids(db) == []
    assert not checkpoint_sizes._waiting


def test_a_save_left_by_an_ended_event_loop_stops_neither_the_next_save_nor_shutdown(db, monkeypatch):
    from infra import background_tasks

    async def never(*_):
        await asyncio.Event().wait()

    async def leave_one_running():
        checkpoint_sizes.start_save("cp-lost")
        await asyncio.sleep(0)

    ended = asyncio.new_event_loop()
    with monkeypatch.context() as held:
        held.setattr(checkpoint_sizes, "run_bulk", never)
        ended.run_until_complete(leave_one_running())
    left = checkpoint_sizes._task
    ended.close()
    assert left is not None and not left.done()

    async def save_then_stop():
        checkpoint_sizes.start_save("cp-1")
        await _settle()
        await background_tasks.drain()

    _install(db, "cp-1", [_entry(1)])
    asyncio.run(save_then_stop())
    assert _saved_ids(db) == ["cp-1"]
