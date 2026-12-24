"""An open live document takes in a change written to its file by a program other than CORSIA.

Only a document someone is looking at is watched; one left open out of view catches up when it is
looked at again.
"""
import asyncio
import base64
import threading
import time
from pathlib import Path
import pytest
import watchfiles.main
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
        frame = await socket.next("doc_update", 10)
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
async def test_a_change_shows_with_no_help_from_the_operating_systems_file_events(ownership_scope, tmp_path, monkeypatch):
    """A busy Mac takes seconds to set up file events, holding up the server, and leaves some changes unreported."""
    from ws import document_control
    opened_on = []

    class SilentEvents:
        def __init__(self, *args):
            opened_on.append(threading.get_ident())

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def watch(self, debounce, step, timeout, stop_event):
            time.sleep(0.05)
            return "stop" if stop_event.is_set() else "timeout"

    monkeypatch.setattr(watchfiles.main, "RustNotify", SilentEvents)
    scope = ownership_scope
    _write(scope, "silent.md", "one\n")
    path = scope["category"] / "silent.md"
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "silent.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(socket, user, opened, True)
        await _no_update(socket)
        assert threading.get_ident() not in opened_on, "nothing sets up file events on the event loop"
        path.write_text("two\n", encoding="utf-8")
        await socket.next("doc_update", 10)
        assert entry.live.text == "two\n"
    finally:
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_a_slow_disk_holds_up_neither_the_server_nor_leaving_the_document(ownership_scope, tmp_path, monkeypatch):
    from doceditor import live_watch
    from ws import document_control
    scope = ownership_scope
    _write(scope, "slow.md", "one\n")
    looking, answer, looked_on = threading.Event(), threading.Event(), []

    def slow_stamp(path):
        looked_on.append(threading.get_ident())
        looking.set()
        answer.wait(5)
        return (1,)

    monkeypatch.setattr(live_watch, "_stamp", slow_stamp)
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "slow.md")
    entry = manager.documents[opened["artifact_id"]]
    try:
        await _focus(socket, user, opened, True)
        assert await asyncio.to_thread(looking.wait, 5)
        assert threading.get_ident() not in looked_on
        started = time.monotonic()
        await _focus(socket, user, opened, False)
        assert entry.watch is None and time.monotonic() - started < 2
    finally:
        answer.set()
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_coming_back_to_a_document_on_a_stalled_disk_never_takes_another_thread(ownership_scope, tmp_path, monkeypatch):
    """Leaving can't end a look the disk hasn't answered, so coming back, or opening it again, waits for that one."""
    from doceditor import live_watch
    from ws import document_control
    scope = ownership_scope
    _write(scope, "stalled.md", "one\n")
    path = scope["category"] / "stalled.md"
    real, answer, running = live_watch._stamp, threading.Event(), []

    def stalled_stamp(path):
        running.append(1)
        answer.wait(20)
        return real(path)

    monkeypatch.setattr(live_watch, "_stamp", stalled_stamp)
    manager = await _manager(scope, tmp_path, monkeypatch)
    socket, user, opened = await _open(scope, "stalled.md")
    try:
        for _ in range(10):
            await _focus(socket, user, opened, True)
            await asyncio.sleep(0.02)
            await _focus(socket, user, opened, False)
        await document_control.disconnect(socket)
        assert opened["artifact_id"] not in manager.documents
        socket, user, opened = await _open(scope, "stalled.md")
        await _focus(socket, user, opened, True)
        await asyncio.sleep(0.1)
        assert len(running) == 1
        # The disk answers: the document on screen catches up and is watched again.
        path.write_text("two\n", encoding="utf-8")
        answer.set()
        await socket.next("doc_update", 10)
        path.write_text("three\n", encoding="utf-8")
        await socket.next("doc_update", 10)
        assert manager.documents[opened["artifact_id"]].live.text == "three\n"
    finally:
        answer.set()
        await document_control.disconnect(socket)
        await manager.close()


@pytest.mark.asyncio
async def test_a_save_that_deletes_the_file_first_never_reads_as_gone(tmp_path, monkeypatch):
    """One look finds no file, the next finds the new one: a single check, for the new file."""
    from doceditor import live_watch
    looks = [(1,), None, (2,), None, None, None]
    checks, done = [], asyncio.Event()

    def stamp(path):
        if not looks:
            loop.call_soon_threadsafe(done.set)
            return None
        checks.append(looks[0])
        return looks.pop(0)

    class Lane:
        closed = False
        took = []

        def take_outside_change(self):
            raise AssertionError("scheduled, never called here")

        def schedule(self, item):
            self.took.append(len(checks))

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(live_watch, "_stamp", stamp)
    monkeypatch.setattr(live_watch, "CHECK_SECONDS", 0)
    lane = Lane()
    watch = live_watch.OutsideWriteWatch(tmp_path / "saved.md", lane)
    await asyncio.wait_for(done.wait(), 5)
    await watch.stop()
    # The first look, the new file (third look), then the file staying away (its second miss, fifth look).
    assert lane.took == [1, 3, 5]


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
        await socket.next("doc_update", 10)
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
    """A watch that failed stays dead only until any viewer's next focus frame, not until every viewer leaves."""
    from doceditor import live_watch
    from ws import document_control
    scope = ownership_scope
    _write(scope, "lost.md", "a\n")
    path = scope["category"] / "lost.md"
    real, calls = live_watch._stamp, []

    def refused_once(path):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("no thread to look with")
        return real(path)

    monkeypatch.setattr(live_watch, "_stamp", refused_once)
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
        await second.next("doc_update", 10)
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
    """Editors and git replace the file by rename; every such save is seen, not only the first."""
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
            await socket.next("doc_update", 10)
            assert entry.live.text == text
    finally:
        await document_control.disconnect(socket)
        await manager.close()
