"""A promote never strands a live edit: the open document is saved into the file before it moves."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from doceditor.live_publication_record import WriteActor
from doceditor.live_runtime import LiveDocuments
from doceditor.live_store import BrowserMessage
from doceditor.live_text import clone
from tests.doc_feedback_helpers import add_comment
from tests.test_durable_writes import _shared_target, _working_file
from tests.test_durable_writes import durable_scope as durable_scope

NOT_SAVED = "This document has changes that couldn’t be saved, so it wasn’t moved. Try again in a moment."
MOVED_FIRST = "This document was moved by another request first, so it wasn’t moved again. Try again from its new place."
NO_VIEWER = "This document has unsaved changes and no one has it open to save them, so it wasn’t moved. Open it, then try again."
STILL_TYPING = "This document is still being typed in, so it wasn’t moved. Try again in a moment."
CARRIED_AND_STALE = pytest.mark.parametrize("stale", [False, True], ids=["carried", "stale"])


async def _open(durable_scope, tmp_path, monkeypatch, stale, name="live.md", *, typed=True):
    """A working file open for editing, with one person's keystroke accepted by the store but not yet saved."""
    from doceditor import live_runtime
    from tools import promote

    workspace, _root, thread_id, db, source, source_id, _text = _working_file(durable_scope, name, stale=stale)
    manager = LiveDocuments(tmp_path / "live", workspace=workspace,
                            db_path=Path(db.execute("PRAGMA database_list").fetchone()[2]))
    monkeypatch.setattr(live_runtime, "_manager", manager)
    monkeypatch.setattr(promote, "_require_context", lambda kwargs: (thread_id, {"project_id": "project-alpha"}))
    entry = await manager.open(source_id, source)
    entry.live.viewer_actor = lambda: WriteActor("ui", "project-alpha", direct_user=True, user_id="u1")
    if not typed:
        return manager, entry, workspace, thread_id, source, source_id
    client = clone(entry.live.doc.get_update())
    vector = client.get_state()
    client["text"].insert(0, "TYPED ")
    entry.live.receive(BrowserMessage("typing", client.get_update(vector)))
    await entry.live.commit_received()
    assert entry.live.text.startswith("TYPED ") and not source.read_text().startswith("TYPED ")
    return manager, entry, workspace, thread_id, source, source_id


async def _promote(workspace, thread_id, source) -> str:
    from tools.promote import PromoteArtifactTool

    return await PromoteArtifactTool(workspace).execute(
        str(source), "planning", "Promoted launch plan", update_trigger="when the plan changes", _thread_id=thread_id)


@CARRIED_AND_STALE
@pytest.mark.asyncio
async def test_promote_carries_the_text_a_person_typed_but_not_yet_saved(durable_scope, tmp_path, monkeypatch, stale):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, stale)
    try:
        receipt = await _promote(workspace, thread_id, source)
        shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
        assert not receipt.startswith("Error"), receipt
        assert shared.read_text().startswith("TYPED ")
        assert not source.exists()
        assert manager.documents == {}
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_tab_reopens_the_carried_document_on_the_shared_path(durable_scope, tmp_path, monkeypatch):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    try:
        await _promote(workspace, thread_id, source)
        shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
        reopened = await manager.open(source_id, shared)
        assert reopened is not entry and reopened.live.path == shared
        assert reopened.live.text == shared.read_text() and reopened.live.text.startswith("TYPED ")
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_an_agent_write_at_the_old_path_gets_the_promoted_pointer(durable_scope, tmp_path, monkeypatch):
    from tools import filesystem_edit, filesystem_rw
    from tools.filesystem_edit import EditFileTool
    from tools.filesystem_gate import AuthorizedPath
    from tools.filesystem_rw import WriteFileTool

    async def authorized(*, path, **kwargs):
        return AuthorizedPath(Path(path).resolve(), reviewed=False)
    monkeypatch.setattr(filesystem_rw, "_resolve_path_for_action", authorized)
    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", authorized)
    # Nothing typed, so the promote cannot carry the identity and leaves the tombstone the pointer reads.
    manager, entry, workspace, thread_id, source, source_id = await _open(
        durable_scope, tmp_path, monkeypatch, True, typed=False)
    context = {"_thread_id": thread_id, "_thread_project_id": "project-alpha"}
    try:
        await _promote(workspace, thread_id, source)
        wrote = await WriteFileTool(workspace=workspace).execute(path=str(source), content="AGENT\n", **context)
        edited = await EditFileTool(workspace=workspace).execute(str(source), old_string="Launch", new_string="L", **context)
        for receipt in (wrote, edited):
            assert "was promoted to" in receipt and "planning/live.md" in receipt, receipt
            assert "Errno" not in receipt and str(workspace) not in receipt.split("promoted to")[0]
        assert not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@CARRIED_AND_STALE
@pytest.mark.asyncio
async def test_a_failed_save_moves_nothing(durable_scope, tmp_path, monkeypatch, stale):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, stale)
    before = source.read_text()
    entry.live.viewer_actor = lambda: None  # no writable viewer can save the typing
    try:
        receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error: " + NO_VIEWER)
        assert "Errno" not in receipt and str(workspace) not in receipt
        assert source.read_text() == before
        assert not (workspace / "projects" / "alpha" / "shared" / "planning" / "live.md").exists()
        assert manager.documents.get(source_id) is entry and entry.live.text.startswith("TYPED ")
    finally:
        await asyncio.wait_for(manager.close(), 20)


@CARRIED_AND_STALE
@pytest.mark.asyncio
async def test_a_tab_left_on_the_old_path_is_refused_and_recreates_nothing(durable_scope, tmp_path, monkeypatch, stale):
    from doceditor.live_lane import Operation

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, stale)
    try:
        await _promote(workspace, thread_id, source)
        result = await entry.lane.submit(Operation("flush", actor=WriteActor(
            "ui", "project-alpha", direct_user=True, user_id="u1")))
        assert result.outcome == "refused" and "reopen" in str(result.refusal)
        assert not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


async def _relocate_with_tool(workspace, thread_id, source_id, target) -> str:
    from tools.artifacts import ArtifactRelocateTool

    return await ArtifactRelocateTool(workspace).execute(source_id, str(target), _thread_id=thread_id)


def _user_of(thread_id):
    from infra.database import get_db

    db = get_db()
    try:
        return str(db.execute("SELECT user_id FROM threads WHERE id=?", (thread_id,)).fetchone()[0])
    finally:
        db.close()


@pytest.fixture
def relocation_context(monkeypatch):
    """The relocate tool resolves the caller's thread through its own context reader."""
    def use(thread_id):
        from tools import artifacts
        monkeypatch.setattr(artifacts, "_require_context", lambda kwargs: (thread_id, {"user_id": _user_of(thread_id)}))
    return use


@pytest.mark.asyncio
async def test_relocate_carries_the_text_a_person_typed_but_not_yet_saved(durable_scope, tmp_path, monkeypatch, relocation_context):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    relocation_context(thread_id)
    target = source.parent / "renamed.md"
    try:
        receipt = await _relocate_with_tool(workspace, thread_id, source_id, target)
        assert not receipt.startswith("Error"), receipt
        assert target.read_text().startswith("TYPED ") and not source.exists()
        assert manager.documents == {}
        reopened = await manager.open(source_id, target)
        assert reopened.live.text == target.read_text()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_failed_save_stops_a_relocate_and_moves_nothing(durable_scope, tmp_path, monkeypatch, relocation_context):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    relocation_context(thread_id)
    entry.live.viewer_actor = lambda: None
    target = source.parent / "renamed.md"
    before = source.read_text()
    try:
        receipt = await _relocate_with_tool(workspace, thread_id, source_id, target)
        assert receipt.startswith("Error: " + NO_VIEWER)
        assert source.read_text() == before and not target.exists()
        assert manager.documents.get(source_id) is entry
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_the_pane_relocate_carries_the_unsaved_text_too(durable_scope, tmp_path, monkeypatch):
    from api import registry_pane

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    async def _auth_stub(token):
        return {"id": _user_of(thread_id)}
    monkeypatch.setattr(registry_pane, "authenticate_async", _auth_stub)
    target = source.parent / "renamed.md"
    try:
        await registry_pane.relocate_artifact_endpoint(
            source_id, "token", registry_pane.ArtifactRelocateBody(thread_id=thread_id, target_path=str(target)))
        assert target.read_text().startswith("TYPED ") and not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@CARRIED_AND_STALE
@pytest.mark.asyncio
async def test_a_save_still_in_flight_when_the_move_starts_lands_in_the_moved_file(durable_scope, tmp_path, monkeypatch, stale):
    from doceditor.live_lane import Operation

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, stale)
    person = WriteActor("ui", "project-alpha", direct_user=True, user_id="u1")
    gate, reached = asyncio.Event(), asyncio.Event()
    original = entry.lane.write

    async def held(*args, **kwargs):
        entry.lane.write = original  # only this one save is held; the hold's own flush runs behind it
        reached.set()
        await gate.wait()
        return await original(*args, **kwargs)
    entry.lane.write = held
    try:
        saving = asyncio.create_task(entry.lane.submit(Operation("replace", content=entry.live.text + "LATE\n", actor=person)))
        await asyncio.wait_for(reached.wait(), 10)
        moving = asyncio.create_task(_promote(workspace, thread_id, source))
        await asyncio.sleep(0.2)
        assert not moving.done()  # the move waits for the save to land
        gate.set()
        receipt = await asyncio.wait_for(moving, 20)
        await asyncio.wait_for(saving, 20)
        shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
        if receipt.startswith("Error"):
            assert source.exists() and not shared.exists()
        else:
            assert shared.read_text().endswith("LATE\n") and shared.read_text().startswith("TYPED ")
            assert not source.exists()
    finally:
        gate.set()
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_caller_with_no_access_cannot_close_a_document_by_relocating_it(durable_scope, tmp_path, monkeypatch):
    from tools import artifacts

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    monkeypatch.setattr(artifacts, "_require_context", lambda kwargs: ("other-thread", {"user_id": "someone-else"}))
    try:
        receipt = await _relocate_with_tool(workspace, "other-thread", source_id, source.parent / "renamed.md")
        assert receipt == "Error: Artifact not found"
        assert manager.documents.get(source_id) is entry and source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_pane_request_for_a_thread_the_caller_does_not_own_closes_nothing(durable_scope, tmp_path, monkeypatch):
    from fastapi import HTTPException

    from api import registry_pane

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    async def _auth_stub2(token):
        return {"id": "someone-else"}
    monkeypatch.setattr(registry_pane, "authenticate_async", _auth_stub2)
    try:
        with pytest.raises(HTTPException) as refused:
            await registry_pane.relocate_artifact_endpoint(
                source_id, "token",
                registry_pane.ArtifactRelocateBody(thread_id=thread_id, target_path=str(source.parent / "renamed.md")))
        assert refused.value.status_code == 404
        assert manager.documents.get(source_id) is entry and source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_promote_the_caller_may_not_make_closes_nobodys_document(durable_scope, tmp_path, monkeypatch):
    from tools import promote

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    monkeypatch.setattr(promote, "_require_context", lambda kwargs: ("other-thread", {"project_id": "project-alpha"}))
    try:
        receipt = await _promote(workspace, "other-thread", source)
        assert receipt.startswith("Error") and "saved" not in receipt
        assert manager.documents.get(source_id) is entry and source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "untouched"])
@pytest.mark.parametrize(("change", "refusal"), [
    ({}, "Promotion destination already exists"),
    ({"category": "nowhere"}, "nowhere"),
    ({"description": " "}, "A description is required"),
    ({"update_trigger": None}, "An `update_trigger` is required"),
], ids=["name-taken", "unknown-category", "no-description", "no-trigger"])
@pytest.mark.asyncio
async def test_a_promote_its_destination_refuses_leaves_the_document_open(
    durable_scope, tmp_path, monkeypatch, change, refusal, typed,
):
    from tools.promote import PromoteArtifactTool

    manager, entry, workspace, thread_id, source, source_id = await _open(
        durable_scope, tmp_path, monkeypatch, False, typed=typed)
    before, shared = source.read_text(), workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
    if not change:
        shared.write_text("already here\n")
    call = {"category": "planning", "description": "Promoted launch plan", "update_trigger": "when it changes", **change}
    try:
        receipt = await PromoteArtifactTool(workspace).execute(str(source), _thread_id=thread_id, **call)
        assert receipt.startswith("Error") and refusal in receipt
        assert manager.documents.get(source_id) is entry and entry.live.text.startswith("TYPED ") is typed
        assert source.read_text() == before
        assert (shared.read_text() if shared.exists() else None) == (None if change else "already here\n")
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "untouched"])
@CARRIED_AND_STALE
@pytest.mark.asyncio
async def test_a_promote_whose_comments_clash_leaves_the_document_open(durable_scope, tmp_path, monkeypatch, stale, typed):
    """An earlier document at the shared path left comments behind, and this file has its own."""
    manager, entry, workspace, thread_id, source, source_id = await _open(
        durable_scope, tmp_path, monkeypatch, stale, typed=typed)
    db, before = durable_scope[3], source.read_text()
    add_comment(db, source_id, author_kind="user", author_id=None, author="Alex")
    db.commit()
    _shared_target(durable_scope, "live.md")
    try:
        receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error") and "both have comments" in receipt
        assert manager.documents.get(source_id) is entry and entry.live.text.startswith("TYPED ") is typed
        assert source.read_text() == before
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_name_taken_after_the_checks_still_refuses_the_promote(durable_scope, tmp_path, monkeypatch):
    """The checks run again under the hold, so a file that arrives in between is not overwritten."""
    from tools import promote

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
    real = promote.hold_for_move

    @asynccontextmanager
    async def taken_meanwhile(documents, path):
        async with real(documents, path):
            shared.write_text("arrived first\n")
            yield
    monkeypatch.setattr(promote, "hold_for_move", taken_meanwhile)
    try:
        receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error") and "Promotion destination already exists" in receipt
        assert shared.read_text() == "arrived first\n" and source.read_text().startswith("TYPED ")
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_the_path_stays_locked_during_a_relocate_even_when_the_document_is_not_open(
    durable_scope, tmp_path, monkeypatch, relocation_context,
):
    """An open that starts mid-move would bind a live entry to the old path, so the lock covers the move."""
    import registry.relocate as relocate

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False, typed=False)
    relocation_context(thread_id)
    await manager.release(source_id, entry)
    assert manager.documents == {}
    locked, original = [], relocate.relocate_artifact

    def watch(*args, **kwargs):
        locked.append(manager._lifetime(source).lock.locked())
        return original(*args, **kwargs)
    monkeypatch.setattr(relocate, "relocate_artifact", watch)
    target = source.parent / "renamed.md"
    try:
        receipt = await _relocate_with_tool(workspace, thread_id, source_id, target)
        assert not receipt.startswith("Error"), receipt
        assert locked == [True] and not manager._lifetime(source).lock.locked()
        assert target.exists() and not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


def _typing(entry, message_id, text):
    """A browser update that inserts ``text`` at the start of the document as it is now."""
    client = clone(entry.live.doc.get_update())
    vector = client.get_state()
    client["text"].insert(0, text)
    entry.live.receive(BrowserMessage(message_id, client.get_update(vector)))


@pytest.mark.asyncio
async def test_typing_that_arrives_after_the_flush_is_saved_before_the_move(durable_scope, tmp_path, monkeypatch):
    """The hold re-checks after each save: a keystroke landing right after the flush is flushed too."""
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    original, injected = entry.lane.submit, []

    async def submit_then_type(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not injected:
            injected.append(True)
            _typing(entry, "after-flush", "LATE ")
        return result
    entry.lane.submit = submit_then_type
    try:
        receipt = await _promote(workspace, thread_id, source)
        shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
        assert injected and not receipt.startswith("Error"), receipt
        assert shared.read_text().startswith("LATE TYPED ") and not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_typing_that_arrives_while_the_document_closes_refuses_the_move(durable_scope, tmp_path, monkeypatch):
    """A keystroke in the instant the entry retires is not acknowledged and not in the file, so nothing moves."""
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    original = manager.release

    async def type_then_release(artifact_id, retiring):
        _typing(retiring, "during-close", "LATE ")
        await original(artifact_id, retiring)
    monkeypatch.setattr(manager, "release", type_then_release)
    try:
        receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error: " + STILL_TYPING), receipt
        shared = workspace / "projects" / "alpha" / "shared" / "planning" / "live.md"
        assert not shared.exists()
        assert source.read_text().startswith("TYPED ") and "LATE" not in source.read_text()
        assert "during-close" in entry.live.received  # still the browser's to resend: it was never acknowledged
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_typing_that_never_stops_says_the_document_is_still_being_typed_in(durable_scope, tmp_path, monkeypatch):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)
    original, rounds = entry.lane.submit, []

    async def submit_then_type(*args, **kwargs):
        result = await original(*args, **kwargs)
        rounds.append(True)
        _typing(entry, f"round-{len(rounds)}", "MORE ")
        return result
    entry.lane.submit = submit_then_type
    try:
        receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error: " + STILL_TYPING), receipt
        assert len(rounds) == 5 and source.exists()
        assert source.read_text().count("MORE ") == 4 and entry.live.text.count("MORE ") == 5  # the last keystroke is unsaved
        assert manager.documents.get(source_id) is entry
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_an_unexpected_save_failure_is_logged_and_still_moves_nothing(durable_scope, tmp_path, monkeypatch, caplog):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False)

    async def broken(*args, **kwargs):
        raise RuntimeError("store exploded")
    entry.lane.submit = broken
    try:
        with caplog.at_level("ERROR", logger="doceditor.live_move_hold"):
            receipt = await _promote(workspace, thread_id, source)
        assert receipt.startswith("Error: " + NOT_SAVED), receipt
        assert "store exploded" not in receipt
        failures = [record for record in caplog.records if record.name == "doceditor.live_move_hold"]
        assert len(failures) == 1 and failures[0].exc_info[1].args == ("store exploded",)
        assert source.exists() and manager.documents.get(source_id) is entry
    finally:
        await asyncio.wait_for(manager.close(), 20)


def _another_relocation_wins_the_race(monkeypatch, thread_id, source_id, winner_target):
    """Before the loser takes its hold, a second relocation of the same artifact has already moved the file."""
    from contextlib import asynccontextmanager

    import doceditor.live_move_hold as hold_module
    from registry.relocate import relocate_artifact

    real = hold_module.hold_for_move

    @asynccontextmanager
    async def raced(documents, path):
        relocate_artifact(source_id, str(winner_target), actor_thread_id=thread_id)
        async with real(documents, path):
            yield
    monkeypatch.setattr(hold_module, "hold_for_move", raced)


@pytest.mark.asyncio
async def test_a_relocate_that_waited_on_a_move_of_the_same_file_is_refused(
    durable_scope, tmp_path, monkeypatch, relocation_context,
):
    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False, typed=False)
    relocation_context(thread_id)
    winner, loser = source.parent / "first.md", source.parent / "second.md"
    _another_relocation_wins_the_race(monkeypatch, thread_id, source_id, winner)
    try:
        receipt = await _relocate_with_tool(workspace, thread_id, source_id, loser)
        assert receipt == f"Error: {MOVED_FIRST}", receipt
        assert winner.exists() and not loser.exists() and not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)


@pytest.mark.asyncio
async def test_a_pane_relocate_that_waited_on_a_move_of_the_same_file_is_refused(durable_scope, tmp_path, monkeypatch):
    from fastapi import HTTPException

    from api import registry_pane

    manager, entry, workspace, thread_id, source, source_id = await _open(durable_scope, tmp_path, monkeypatch, False, typed=False)
    async def _auth_stub3(token):
        return {"id": _user_of(thread_id)}
    monkeypatch.setattr(registry_pane, "authenticate_async", _auth_stub3)
    winner, loser = source.parent / "first.md", source.parent / "second.md"
    _another_relocation_wins_the_race(monkeypatch, thread_id, source_id, winner)
    try:
        with pytest.raises(HTTPException) as refused:
            await registry_pane.relocate_artifact_endpoint(
                source_id, "token", registry_pane.ArtifactRelocateBody(thread_id=thread_id, target_path=str(loser)))
        assert refused.value.status_code == 400 and refused.value.detail == MOVED_FIRST
        assert winner.exists() and not loser.exists() and not source.exists()
    finally:
        await asyncio.wait_for(manager.close(), 20)
