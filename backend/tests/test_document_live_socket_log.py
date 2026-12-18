"""An incident report needs to know whether the person's document was disconnected, so each live-document
socket open and close is logged with its artifact id and nothing else; the gap is read from the timestamps."""
import logging

import pytest

from tests.test_document_live_file_tools import opened
from tests.test_document_live_transport import Socket
from tests.test_shared_document_ownership import ownership_scope as ownership_scope
from ws import document_control, document_socket_log


@pytest.mark.asyncio
async def test_each_live_document_socket_open_and_close_is_logged_with_the_artifact_id_only(
        ownership_scope, tmp_path, monkeypatch, caplog):
    scope = ownership_scope
    manager, entry, _ = await opened(scope, tmp_path, monkeypatch)
    for registry in ("_subscriptions", "_tasks", "_openings", "_commits"):
        monkeypatch.setattr(document_control, registry, {})
    user = {"id": scope["db"].execute("SELECT user_id FROM threads WHERE id=?", (scope["owner"],)).fetchone()[0]}
    artifact_id = next(iter(manager.documents))
    caplog.set_level(logging.INFO, logger=document_socket_log.log.name)

    first = Socket()
    await document_control.handle_frame(first, user, {"type": "doc_open", "path": str(entry.live.path),
        "project_id": "project-alpha", "thread_id": scope["owner"], "request_id": "open-one"})
    await first.next("doc_opened")
    assert artifact_id in document_control._subscriptions[first]
    opening = [record.getMessage() for record in caplog.records if "socket opened for" in record.getMessage()]
    assert opening == [f"Live document socket opened for {artifact_id}"]

    await document_control.disconnect(first)
    closed = [record.getMessage() for record in caplog.records if "socket closed for" in record.getMessage()]
    assert closed == [f"Live document socket closed for {artifact_id}"]

    second = Socket()
    await document_control.handle_frame(second, user, {"type": "doc_open", "path": str(entry.live.path),
        "project_id": "project-alpha", "thread_id": scope["owner"], "request_id": "open-two"})
    await second.next("doc_opened")
    reopened = [record.getMessage() for record in caplog.records if "socket opened for" in record.getMessage()]
    assert reopened == [f"Live document socket opened for {artifact_id}"] * 2
    # No path and no text of the document travels on these lines.
    assert entry.live.path.name not in "\n".join(record.getMessage() for record in caplog.records)