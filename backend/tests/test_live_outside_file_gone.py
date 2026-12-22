"""An open live document whose file another program removes or renames says so, and keeps its text (#3842 case 1).

The outside-write watch finds the file gone; every viewer is told on the document's blocking bar, a viewer
opening later is told the same, and the notice clears once the file is back and imported. CORSIA's own
moves go through the move hold, which closes the document first, so they never show it.
"""
import asyncio
import json
import sqlite3

import pytest

from doceditor.document_save_errors import OUTSIDE_GONE_MESSAGE
from tests.test_document_live_outside_write import _manager, _open
from tests.test_shared_document_ownership import ownership_scope as ownership_scope, _write

BODY = "# Page\n\nThe person's words stay on screen.\n"


async def _page(scope, tmp_path, monkeypatch):
    _write(scope, "gone.md", BODY)
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "gone.md")
    return manager, socket, manager.documents[opened["artifact_id"]], scope["category"] / "gone.md"


async def _close(manager, socket):
    from ws import document_control
    await document_control.disconnect(socket)
    await manager.close()


async def _gone_notice(socket):
    frame = await socket.next("doc_error")
    while frame.get("kind") != "file_gone":
        frame = await socket.next("doc_error")
    return frame


async def _no_gone_notice(socket, seconds=0.5):
    async def watch():
        while True:
            frame = await socket.next("doc_error", timeout=seconds * 4)
            if frame.get("kind") == "file_gone":
                return frame
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(watch(), seconds)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["deleted", "renamed"])
async def test_a_file_removed_outside_corsia_is_shown_as_gone_and_the_text_stays(ownership_scope, tmp_path, monkeypatch, how):
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        if how == "deleted":
            path.unlink()
        else:
            path.rename(path.with_name("elsewhere.md"))
        await entry.lane.take_outside_change()
        frame = await asyncio.wait_for(_gone_notice(socket), 2)
        assert frame["blocking"] is True
        assert frame["message"] == OUTSIDE_GONE_MESSAGE
        assert isinstance(frame["failure_generation"], int) and frame["failure_generation"] > 0
        assert frame["store_id"] == entry.live.store.store_id
        assert entry.live.text == BODY
        # A second look at the same gone file does not announce or record it again.
        await entry.lane.take_outside_change()
        await _no_gone_notice(socket)
        recorded = ownership_scope["db"].execute(
            "SELECT attributes FROM outcome_events WHERE event_name=?", ("document.file.gone_while_open",)).fetchall()
        assert [json.loads(row[0]) for row in recorded] == [{"artifact_id": entry.artifact_id}]
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_the_gone_notice_reaches_a_viewer_who_opens_later_and_clears_when_the_file_returns(ownership_scope, tmp_path, monkeypatch):
    from ws.document_failures import failure_state
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        path.unlink()
        await entry.lane.take_outside_change()
        shown = await asyncio.wait_for(_gone_notice(socket), 2)
        state = await failure_state(entry, reconcile=True)
        assert {"kind": "file_gone", "message": OUTSIDE_GONE_MESSAGE,
                "failure_generation": shown["failure_generation"]} in state["blocking"]

        path.write_text(BODY, encoding="utf-8")
        await entry.lane.take_outside_change()
        cleared = await socket.next("doc_cleared")
        while cleared.get("kind") != "file_gone":
            cleared = await socket.next("doc_cleared")
        assert cleared["clears_through"] >= shown["failure_generation"]
        state = await failure_state(entry, reconcile=True)
        assert all(row["kind"] != "file_gone" for row in state["blocking"])
        assert {"kind": "file_gone", "clears_through": shown["failure_generation"]} in state["failure_clears"]
        assert entry.live.text == BODY
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_a_viewer_who_left_while_the_file_was_gone_has_the_notice_cleared_on_reopen(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        path.unlink()
        await entry.lane.take_outside_change()
        shown = await asyncio.wait_for(_gone_notice(socket), 2)
        # The only viewer's connection drops while the file is gone, so the document is released.
        await document_control.disconnect(socket)
        assert entry.artifact_id not in manager.documents

        path.write_text(BODY, encoding="utf-8")
        # The server's clock stepped back an hour in between; ordering must not depend on it.
        import time
        real_ns = time.time_ns
        monkeypatch.setattr(time, "time_ns", lambda: real_ns() - 3_600_000_000_000)
        socket, _user, reopened = await _open(ownership_scope, "gone.md")
        assert reopened["store_id"] == shown["store_id"]
        assert all(row["kind"] != "file_gone" for row in reopened["blocking"])
        clears = [row for row in reopened["failure_clears"] if row["kind"] == "file_gone"]
        assert clears and clears[0]["clears_through"] >= shown["failure_generation"]

        # The new lane's first look at the file drops the record the earlier lane left.
        entry = manager.documents[reopened["artifact_id"]]
        assert entry.live.store.failure("file_gone") is not None
        await entry.lane.take_outside_change()
        assert entry.live.store.failure("file_gone") is None

        # A later notice orders after every clear the viewer was sent, from the store, not a clock.
        path.unlink()
        await entry.lane.take_outside_change()
        again = await asyncio.wait_for(_gone_notice(socket), 2)
        assert again["failure_generation"] > clears[0]["clears_through"]
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_a_file_back_with_other_text_clears_the_notice_and_takes_the_text_in(ownership_scope, tmp_path, monkeypatch):
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        path.unlink()
        await entry.lane.take_outside_change()
        await asyncio.wait_for(_gone_notice(socket), 2)
        path.write_text(BODY + "\nRestored with more.\n", encoding="utf-8")
        await entry.lane.take_outside_change()
        cleared = await socket.next("doc_cleared")
        while cleared.get("kind") != "file_gone":
            cleared = await socket.next("doc_cleared")
        assert entry.live.text == BODY + "\nRestored with more.\n"
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_a_refused_clear_keeps_the_notice_until_the_next_look_clears_it(ownership_scope, tmp_path, monkeypatch):
    from ws.document_failures import failure_state
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        path.unlink()
        await entry.lane.take_outside_change()
        shown = await asyncio.wait_for(_gone_notice(socket), 2)
        path.write_text(BODY, encoding="utf-8")
        with monkeypatch.context() as refused:
            def refuse(_kind):
                raise sqlite3.OperationalError("database is locked")
            refused.setattr(entry.live.store, "clear_failure", refuse)
            with pytest.raises(sqlite3.OperationalError):
                await entry.lane.take_outside_change()
        # Nothing was cleared, so a viewer opening now is still told what the first viewer sees.
        state = await failure_state(entry, reconcile=True)
        assert {"kind": "file_gone", "message": OUTSIDE_GONE_MESSAGE,
                "failure_generation": shown["failure_generation"]} in state["blocking"]

        await entry.lane.take_outside_change()
        cleared = await socket.next("doc_cleared")
        while cleared.get("kind") != "file_gone":
            cleared = await socket.next("doc_cleared")
        assert cleared["clears_through"] >= shown["failure_generation"]
        assert entry.live.store.failure("file_gone") is None
    finally:
        await _close(manager, socket)


@pytest.mark.asyncio
async def test_corsias_own_move_never_shows_the_gone_notice(ownership_scope, tmp_path, monkeypatch):
    from doceditor.live_move_hold import hold_for_move
    manager, socket, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        async with hold_for_move(manager, path):
            path.rename(path.with_name("moved.md"))
        await entry.lane.take_outside_change()
        await _no_gone_notice(socket)
    finally:
        await _close(manager, socket)
