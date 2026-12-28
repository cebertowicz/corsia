"""A person whose document's file is gone reads plain words, never the system's error text or a path (#4326)."""
import errno

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from doceditor.document_save_errors import MISSING_DOCUMENT_MESSAGE, MISSING_SAVE_MESSAGE
from tests.test_document_live_outside_write import _manager, _open
from tests.test_shared_document_ownership import ownership_scope as ownership_scope, _write


async def _page(scope, tmp_path, monkeypatch):
    _write(scope, "gone.md", "# Page\n")
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "gone.md")
    return manager, socket, user, manager.documents[opened["artifact_id"]], scope["category"] / "gone.md"


async def _refusal(socket, user, entry, frame):
    from ws import document_control
    await document_control.handle_frame(socket, user, {
        "artifact_id": entry.artifact_id, "store_id": entry.live.store.store_id, "request_id": "r1", **frame})
    answer = await socket.next("doc_error")
    while answer.get("request_id") != "r1":
        answer = await socket.next("doc_error")
    return answer


@pytest.mark.asyncio
@pytest.mark.parametrize(("frame", "message"), [
    ({"type": "doc_flush"}, MISSING_SAVE_MESSAGE),
    ({"type": "doc_flush", "retry": True}, MISSING_SAVE_MESSAGE),
    ({"type": "doc_replace", "text": "# New\n"}, MISSING_DOCUMENT_MESSAGE),
])
async def test_a_live_save_of_a_deleted_document_is_refused_in_plain_words(
        ownership_scope, tmp_path, monkeypatch, frame, message):
    from ws import document_control
    manager, socket, user, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    try:
        path.unlink()
        answer = await _refusal(socket, user, entry, frame)
        assert (answer["kind"], answer["message"]) == ("no_such_file", message)
        assert answer["blocking"] is False
        assert not path.exists()
        assert entry.live.text == "# Page\n"
    finally:
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_another_missing_file_during_a_save_is_not_called_a_deleted_document(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    manager, socket, user, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)

    async def missing_elsewhere(_operation, **_kwargs):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(tmp_path / "other"))

    try:
        monkeypatch.setattr(entry.lane, "submit", missing_elsewhere)
        answer = await _refusal(socket, user, entry, {"type": "doc_flush"})
        assert answer["kind"] == "refused"
        assert answer["message"] != MISSING_SAVE_MESSAGE
        assert path.exists()
    finally:
        monkeypatch.undo()
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("by_id", [False, True])
async def test_opening_a_deleted_document_live_names_no_path(ownership_scope, tmp_path, monkeypatch, by_id):
    from ws import document_control
    manager, socket, user, entry, path = await _page(ownership_scope, tmp_path, monkeypatch)
    artifact_id = entry.artifact_id
    try:
        await document_control.disconnect(socket)
        path.unlink()
        frame = {"type": "doc_open", "path": str(path), "project_id": "project-alpha",
                 "thread_id": ownership_scope["owner"], "request_id": "r1"}
        if by_id:
            frame["registered_artifact_id"] = artifact_id
        await document_control.handle_frame(socket, user, frame)
        answer = await socket.next("doc_error")
        assert answer["message"] == "No such file"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_registering_a_missing_path_names_no_path(ownership_scope, monkeypatch):
    from api import files
    scope = ownership_scope
    owner = scope["db"].execute("SELECT user_id FROM threads WHERE id=?", (scope["owner"],)).fetchone()[0]

    async def signed_in(_token):
        return {"id": owner}

    monkeypatch.setattr(files, "authenticate_async", signed_in)
    app = FastAPI()
    app.include_router(files.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        route = next(r.path for r in files.router.routes if r.path.endswith("/register"))
        response = await client.post(route, params={"token": "test"}, json={
            "path": str(scope["category"] / "never.md"), "project_id": "project-alpha", "thread_id": scope["owner"]})
    assert (response.status_code, response.json()["detail"]) == (404, "No such file")


def test_reading_a_missing_path_names_no_path_and_logs_the_reason(ownership_scope, caplog):
    from api.files_load import checked_read_path
    path = ownership_scope["category"] / "never.md"
    with pytest.raises(HTTPException) as refused:
        checked_read_path(str(path), "project-alpha", ownership_scope["db"])
    assert (refused.value.status_code, refused.value.detail) == (404, "No such file")
    # The server's log handlers keep WARNING and above: below that the reason would be recorded nowhere.
    assert [r.levelname for r in caplog.records if str(path) in r.getMessage()] == ["WARNING"]
