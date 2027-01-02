"""Only text the person changed becomes a new approved version; closing the page alone never does."""

import asyncio
import base64
import hashlib
from pathlib import Path

import pytest

from doceditor.live_document import BrowserMessage, LiveDocument
from doceditor.live_runtime import LiveDocuments
from doceditor.live_text import clone
from plans.approval_records import record_approval
from registry import service
from tests.test_document_live_transport import Socket
from tests.test_shared_document_ownership import ownership_scope as ownership_scope, _write

REST = "\n## Notes\n\nold notes\n"
APPROVED = "approved text\n" + REST
TYPED = "typed approved text\n" + REST


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _rows(db, artifact_id):
    return [(row["source"], row["doc_sha256"]) for row in db.execute(
        "SELECT source,doc_sha256 FROM artifact_approvals WHERE artifact_id=? ORDER BY at,rowid", (artifact_id,))]


async def _until(done):
    """Wait for background publication, which shutdown would otherwise leave owed until the next start."""
    for _ in range(500):
        if await done():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("publication still owed")


async def _settled(entry):
    async def nothing_owed():
        return await asyncio.to_thread(entry.live.store.next_publication) is None
    await _until(nothing_owed)


@pytest.mark.asyncio
@pytest.mark.parametrize("steps,approved", [
    ((), None),
    (("agent",), None),
    (("outside",), None),
    (("type",), TYPED),
    (("agent", "type"), TYPED.replace("old", "agent")),
    (("type", "agent"), TYPED.replace("old", "agent")),
    (("type", "save", "agent"), TYPED),
], ids=["nothing", "agent", "outside", "typing", "agent-then-typing", "agent-saves-the-typing", "agent-after-the-save"])
async def test_what_closing_an_approved_page_records(ownership_scope, tmp_path, monkeypatch, steps, approved):
    from doceditor import live_runtime
    from tools import filesystem_edit
    from tools.filesystem_edit import EditFileTool
    from tools.filesystem_gate import AuthorizedPath
    from tools.filesystem_rw import ReadFileTool
    from ws import document_control

    async def authorized(*, path, **kwargs):
        return AuthorizedPath(Path(path).resolve(), reviewed=False)

    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", authorized)
    scope, db = ownership_scope, ownership_scope["db"]
    _write(scope, "live.md", APPROVED)
    path = scope["category"] / "live.md"
    manager = LiveDocuments(tmp_path / "live", workspace=scope["workspace"],
                            db_path=Path(db.execute("PRAGMA database_list").fetchone()[2]))
    monkeypatch.setattr(live_runtime, "_manager", manager)
    user = {"id": db.execute("SELECT user_id FROM threads WHERE id=?", (scope["owner"],)).fetchone()[0]}
    agent = {"_thread_id": scope["owner"], "_thread_project_id": "project-alpha"}
    socket = Socket()
    try:
        await document_control.handle_frame(socket, user, {
            "type": "doc_open", "path": str(path), "project_id": "project-alpha",
            "thread_id": scope["owner"], "request_id": "open"})
        opened = await socket.next("doc_opened")
        artifact_id, entry = opened["artifact_id"], manager.documents[opened["artifact_id"]]
        frame = {"artifact_id": artifact_id, "store_id": opened["store_id"]}
        record_approval(db, artifact_id=artifact_id, node_id=None, source="bar", source_id="hold",
                        copy_path="no-copy", doc_sha256=_sha(APPROVED), images=[])
        db.commit()
        for step in steps:
            before = _rows(db, artifact_id)
            if step == "type":
                client = clone(entry.live.doc.get_update())
                vector = client.get_state()
                client["text"].insert(0, "typed ")
                await document_control.handle_frame(socket, user, {
                    **frame, "type": "doc_update", "message_id": "typing",
                    "update": base64.b64encode(client.get_update(vector)).decode()})
                await socket.next("doc_ack")
            elif step == "save":
                await document_control.handle_frame(socket, user, {**frame, "type": "doc_flush", "request_id": "save"})
                await socket.next("doc_saved")
                await _settled(entry)
            elif step == "outside":
                path.write_text(APPROVED.replace("old", "outside"))
                await entry.lane.take_outside_change()
            else:
                # Another section than the person's, whose turn would hold the edit until they leave it.
                await ReadFileTool(workspace=scope["workspace"]).execute(str(path), **agent)
                wrote = await EditFileTool(workspace=scope["workspace"]).execute(
                    path=str(path), old_string="old notes", new_string="agent notes", **agent)
                assert "agent notes" in path.read_text(), wrote
                await _settled(entry)
                assert _rows(db, artifact_id) == before  # an agent's write never approves, whatever it carries
        if steps == ("type", "agent"):
            assert path.read_text() == approved  # the agent's write took the typing to the file first
        await document_control.disconnect(socket)

        async def published():
            return not manager.publishers
        await _until(published)
    finally:
        await document_control.disconnect(socket)
        await manager.close()
    found = _rows(db, artifact_id)
    assert found == [("bar", _sha(APPROVED)), *([("save", _sha(approved))] if approved else [])]


@pytest.mark.asyncio
async def test_typing_received_before_a_restart_is_still_the_persons_to_save(tmp_path):
    path, state = tmp_path / "page.md", tmp_path / "page.live"
    path.write_text(APPROVED)
    live = await LiveDocument.open(path, state)
    assert live.typing == live.typing_saved
    client = clone(live.doc.get_update())
    vector = client.get_state()
    client["text"].insert(0, "typed ")
    assert live.receive(BrowserMessage("typing", client.get_update(vector)))
    await live.commit_received()
    live.close()

    reopened = await LiveDocument.open(path, state)
    try:
        assert reopened.text == TYPED
        assert reopened.typing > reopened.typing_saved
    finally:
        reopened.close()


def test_an_ordinary_save_of_unchanged_text_records_nothing(ownership_scope):
    from doceditor.document_save import DocumentSave, _write_document

    scope, db = ownership_scope, ownership_scope["db"]
    path = scope["root"] / ".threads" / scope["owner"] / "page.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("agent text\n")
    service.register_write_strict(scope["owner"], str(path), db=db)
    artifact = service.find_file_identity(str(path), db=db)
    record_approval(db, artifact_id=artifact["id"], node_id=None, source="bar", source_id="hold",
                    copy_path="no-copy", doc_sha256=_sha(APPROVED), images=[])
    db.commit()

    def save(text):
        _write_document(DocumentSave(str(path), text, project_id="project-alpha", thread_id=scope["owner"]),
                        path, direct_user=True)
        return _rows(db, artifact["id"])

    assert save("agent text\n") == [("bar", _sha(APPROVED))]
    assert save("my text\n") == [("bar", _sha(APPROVED)), ("save", _sha("my text\n"))]
