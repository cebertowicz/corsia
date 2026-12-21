"""An open live document takes in a change written to its file by a program other than CORSIA.

Only a document someone is looking at is watched; one left open out of view catches up when it is
looked at again.
"""
import asyncio
import base64
from pathlib import Path
import pytest
from doceditor.live_runtime import LiveDocuments
from doceditor.live_text import clone
from tests.test_document_live_transport import Socket
from tests.test_shared_document_ownership import ownership_scope as ownership_scope, _write


async def _manager(scope, tmp_path, monkeypatch):
    from doceditor import live_runtime
    from ws import document_control
    manager = LiveDocuments(tmp_path / "live", workspace=scope["workspace"],
        db_path=Path(scope["db"].execute("PRAGMA database_list").fetchone()[2]))
    monkeypatch.setattr(live_runtime, "_manager", manager)
    for attr in ("_subscriptions", "_tasks", "_openings", "_commits"):
        monkeypatch.setattr(document_control, attr, {})
    return manager


async def _open(scope, name):
    from ws import document_control
    user = {"id": scope["db"].execute("SELECT user_id FROM threads WHERE id=?", (scope["owner"],)).fetchone()[0]}
    socket = Socket()
    await document_control.handle_frame(socket, user, {"type": "doc_open", "path": str(scope["category"] / name),
        "project_id": "project-alpha", "thread_id": scope["owner"]})
    opened = await socket.next("doc_opened")
    return socket, user, opened


async def _focus(socket, user, opened, focused: bool):
    from ws import document_control
    await document_control.handle_frame(socket, user, {"type": "doc_focus", "artifact_id": opened["artifact_id"],
        "store_id": opened["store_id"], "focused": focused})


async def _no_update(socket, seconds=1.0):
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(socket.next("doc_update"), seconds)


@pytest.mark.asyncio
async def test_the_document_in_focus_takes_in_an_outside_write_without_any_action(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    scope = ownership_scope
    _write(scope, "outside.md", "first line\n")
    path = scope["category"] / "outside.md"
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "outside.md")
    viewer = clone(base64.b64decode(opened["update"]))
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(socket, user, opened, True)
        await asyncio.sleep(0.3)  # the watch is running before the outside program writes
        path.write_text("first line\nwritten by a shell\n", encoding="utf-8")
        frame = await asyncio.wait_for(socket.next("doc_update"), 5)
        viewer.apply_update(base64.b64decode(frame["update"]))
        assert str(viewer["text"]) == "first line\nwritten by a shell\n"
        assert entry.live.text == "first line\nwritten by a shell\n"
        watch = entry.watch
    finally:
        await document_control.disconnect(socket)
    # The last viewer left: the document is released and its watch has stopped.
    assert opened["artifact_id"] not in manager.documents
    assert entry.watch is None and watch._task.done()
    await manager.close()


@pytest.mark.asyncio
async def test_a_document_out_of_view_is_not_watched_and_catches_up_when_looked_at(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    scope = ownership_scope
    _write(scope, "background.md", "one\n")
    path = scope["category"] / "background.md"
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "background.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        assert entry.watch is None
        path.write_text("one\nwritten while out of view\n", encoding="utf-8")
        await _no_update(socket)
        assert entry.live.text == "one\n"
        # Looked at again: the file is checked once, at once.
        await _focus(socket, user, opened, True)
        await asyncio.wait_for(socket.next("doc_update"), 5)
        assert entry.live.text == "one\nwritten while out of view\n"
        assert entry.watch is not None
        # Out of view again: the watch stops and later writes wait for the next look.
        watch = entry.watch
        await _focus(socket, user, opened, False)
        assert entry.watch is None and watch._task.done()
        path.write_text("one\nwritten while out of view\nand again\n", encoding="utf-8")
        await _no_update(socket)
        assert entry.live.text == "one\nwritten while out of view\n"
    finally:
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_the_watch_follows_whichever_viewer_is_looking(ownership_scope, tmp_path, monkeypatch):
    """A second viewer with the document out of view neither starts the watch nor keeps it once the looker leaves."""
    from ws import document_control
    scope = ownership_scope
    _write(scope, "shared.md", "a\n")
    manager = await _manager(scope, tmp_path, monkeypatch)
    looking, user, opened = await _open(scope, "shared.md")
    background, _, _ = await _open(scope, "shared.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(looking, user, opened, True)
        await _focus(background, user, opened, False)
        assert entry.watch is not None
        watch = entry.watch
        await document_control.disconnect(looking)
        assert opened["artifact_id"] in manager.documents
        assert entry.watch is None and watch._task.done()
    finally:
        await document_control.disconnect(background)
        await manager.close()


@pytest.mark.asyncio
async def test_a_watch_that_ended_on_its_own_is_replaced_by_the_next_focus_frame(ownership_scope, tmp_path, monkeypatch):
    """A watch the OS stopped stays dead only until any viewer's next focus frame, not until every viewer leaves."""
    from doceditor import live_watch
    from ws import document_control
    scope = ownership_scope
    _write(scope, "lost.md", "a\n")
    path = scope["category"] / "lost.md"
    real, calls = live_watch.awatch, []

    def refused_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("watch refused")
        return real(*args, **kwargs)

    monkeypatch.setattr(live_watch, "awatch", refused_once)
    manager = await _manager(scope, tmp_path, monkeypatch)
    first, user, opened = await _open(scope, "lost.md")
    second, _, _ = await _open(scope, "lost.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(first, user, opened, True)
        dead = entry.watch
        await asyncio.wait_for(asyncio.shield(dead._task), 5)
        assert dead._task.done()
        # The first viewer is still looking; the second one comes into view.
        await _focus(second, user, opened, True)
        assert entry.watch is not dead and not entry.watch._task.done()
        await asyncio.sleep(0.3)
        path.write_text("a\nwritten after the watch came back\n", encoding="utf-8")
        await asyncio.wait_for(second.next("doc_update"), 5)
        assert entry.live.text == "a\nwritten after the watch came back\n"
    finally:
        await document_control.disconnect(first)
        await document_control.disconnect(second)
        await manager.close()


@pytest.mark.asyncio
async def test_a_focus_frame_must_say_true_or_false(ownership_scope, tmp_path, monkeypatch):
    from ws import document_control
    scope = ownership_scope
    _write(scope, "frame.md", "x\n")
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "frame.md")
    try:
        await document_control.handle_frame(socket, user, {"type": "doc_focus", "artifact_id": opened["artifact_id"],
            "store_id": opened["store_id"], "focused": "yes"})
        error = await socket.next("doc_error")
        assert "focus" in error["message"]
        assert manager.documents[opened["artifact_id"]].watch is None
    finally:
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_an_outside_save_by_rename_reaches_the_document_in_focus(ownership_scope, tmp_path, monkeypatch):
    """Editors and git replace the file by rename; the watch is on the folder, so it sees every such save."""
    from ws import document_control
    scope = ownership_scope
    _write(scope, "renamed.md", "one\n")
    path = scope["category"] / "renamed.md"
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "renamed.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(socket, user, opened, True)
        await asyncio.sleep(0.3)
        for text in ("one\ntwo\n", "one\ntwo\nthree\n"):
            temporary = path.with_name(".renamed.md.tmp")
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(path)
            await asyncio.wait_for(socket.next("doc_update"), 5)
            assert entry.live.text == text
    finally:
        await document_control.disconnect(socket)
        await manager.close()
