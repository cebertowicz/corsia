"""#5142: opening a document while another connection holds its store's write lock."""
import asyncio
import base64
import hashlib
import sqlite3

import pytest

from doceditor.live_admission import OpenRefused
from doceditor.live_lane import DocumentLane
from doceditor.live_store import LiveStore, PendingWrite
from doceditor.live_text import clone, create
from tests.test_document_live_legacy_save import old_client, save_old
from tests.test_document_live_refused_store import _closed, _events, _store_path
from tests.test_document_live_transport import Socket
from tests.test_shared_document_ownership import ownership_scope as ownership_scope


def _hold_writes(store):
    """Stand in for another connection's commit: readers get through, writers wait and are refused."""
    holder = sqlite3.connect(store, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    return holder


def _changed_outside(store, path):
    path.write_text("outside\n")
    return "outside\n"


def _left_a_write_pending(store, path):
    """A write recorded but never put in the file, as a crash leaves it: loading discards it."""
    live = LiveStore(store)
    candidate = create("CANDIDATE\n").get_update()
    live.record_pending(PendingWrite("crashed", candidate, candidate, live.mirror().file_hash,
                                     hashlib.sha256(b"CANDIDATE\n").hexdigest()))
    return path.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("closed_change", [_changed_outside, _left_a_write_pending])
async def test_an_open_that_must_write_is_unavailable_until_the_commit_ends(
        ownership_scope, tmp_path, monkeypatch, closed_change):
    from tools.filesystem_rw import WriteFileTool
    scope = ownership_scope
    manager, artifact_id, path, context = await _closed(scope, tmp_path, monkeypatch)
    store = _store_path(manager, artifact_id)
    expected = closed_change(store, path)
    events = _events(monkeypatch)
    holder = _hold_writes(store)
    try:
        with pytest.raises(OpenRefused) as refused:
            await manager.open(artifact_id, path)
        assert refused.value.kind == "store_unavailable" and refused.value.blocking
        assert [(action, properties["phase"]) for _, action, properties in events] == [("store_unavailable", "open")]
        async with old_client(scope, monkeypatch) as client:
            response = await save_old(client, path, "LEGACY")
        assert response.status_code == 409 and response.json()["detail"]["code"] == "store_unavailable"
        written = await WriteFileTool(workspace=scope["workspace"]).execute(path=str(path), content="AGENT", **context)
        assert written.startswith("Error") and "store_unavailable" in written
        assert path.read_text() == expected and manager.documents == {}
        holder.rollback()
        entry = await manager.open(artifact_id, path)
        assert entry.live.text == expected and entry.live.store.pending() is None
        assert manager.refused_stores == {}
    finally:
        holder.close()
        await manager.close()


@pytest.mark.asyncio
async def test_a_refused_document_stays_refused_while_it_is_opened_again(ownership_scope, tmp_path, monkeypatch):
    from tools.filesystem_rw import WriteFileTool
    scope = ownership_scope
    manager, artifact_id, path, context = await _closed(scope, tmp_path, monkeypatch)
    expected = _changed_outside(_store_path(manager, artifact_id), path)
    holder = _hold_writes(_store_path(manager, artifact_id))
    loading, proceed = asyncio.Event(), asyncio.Event()
    load = DocumentLane.load

    async def held_load(lane):
        loading.set()
        await proceed.wait()
        return await load(lane)

    try:
        with pytest.raises(OpenRefused):
            await manager.open(artifact_id, path)
        monkeypatch.setattr(DocumentLane, "load", held_load)
        again = asyncio.create_task(manager.open(artifact_id, path))
        await asyncio.wait_for(loading.wait(), 5)
        written = await WriteFileTool(workspace=scope["workspace"]).execute(path=str(path), content="AGENT", **context)
        assert written.startswith("Error") and "store_unavailable" in written
        assert path.read_text() == expected
        holder.rollback()
        proceed.set()
        assert (await again).live.text == expected and manager.refused_stores == {}
    finally:
        proceed.set()
        holder.close()
        await manager.close()


@pytest.mark.asyncio
async def test_typing_refused_during_the_commit_is_kept_and_acknowledged_once(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    scope = ownership_scope
    manager, artifact_id, path, _ = await _closed(scope, tmp_path, monkeypatch)
    user = {"id": scope["db"].execute("SELECT user_id FROM threads WHERE id=?", (scope["owner"],)).fetchone()[0]}
    holder = _hold_writes(_store_path(manager, artifact_id))
    socket = Socket()

    async def type_at_start(text):
        vector = client.get_state()
        client["text"].insert(0, text)
        await document_control.handle_frame(socket, user, {
            "type": "doc_update", "artifact_id": artifact_id, "store_id": opened["store_id"], "message_id": text,
            "update": base64.b64encode(client.get_update(vector)).decode()})

    try:
        await document_control.handle_frame(socket, user, {
            "type": "doc_open", "path": str(path), "project_id": "project-alpha"})
        opened = await socket.next("doc_opened")
        assert opened["live"] is True
        client = clone(base64.b64decode(opened["update"]))
        await type_at_start("first ")
        refused = await socket.next("doc_error", timeout=5)
        assert refused["kind"] == "store_refused"
        holder.rollback()
        await type_at_start("second ")
        acknowledged = []
        while "second " not in acknowledged:
            acknowledged += (await socket.next("doc_ack", timeout=5))["message_ids"]
        assert acknowledged == ["first ", "second "]
    finally:
        holder.close()
        await document_control.disconnect(socket)
        await manager.close()
    stored = create("")
    for update in LiveStore(_store_path(manager, artifact_id)).load_updates():
        stored.apply_update(update)
    assert str(stored["text"]) == "second first a b\nsecond\n"
