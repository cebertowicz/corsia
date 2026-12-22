"""edit_file, multi_edit, write_file and read_file say when nothing was done, whatever their first word.

A single edit whose old_string matches more than once ("Warning: ...") and a locked or
damaged PDF return no result, yet neither starts with "Error", so the prefix rule read
them as done (corsia#4149). Each now reports failed itself. Failures that already
started with "Error" still read failed. A live-document write that did not start or is
still settling keeps its untyped receipt, as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from infra.tool_result_errors import is_error_result, reported_failure
from pdf_fixtures import LOCKED_PDF
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

_CUR = "thread-CUR"
_HINT = "Analyze the error above"
_LOCKED = (
    "This PDF needs a password to open, so it can't be read here. "
    "Tell the person, and ask them for a copy without a password."
)
_DAMAGED = "This PDF is damaged or unreadable. Try another copy of the file."


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    from tools import sandbox_config

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.md").write_text("one\ntwo\none\n", encoding="utf-8")
    (ws / "locked.pdf").write_bytes(LOCKED_PDF)
    (ws / "bad.pdf").write_bytes(b"%PDF-1.4 this is not a pdf")
    monkeypatch.setattr(sandbox_config, "WORKSPACE", ws)
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [ws])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    monkeypatch.setattr(sandbox_config, "_list_authoritative_repo_policies", lambda **_: [])
    return ws


async def _call(ws: Path, monkeypatch, name: str, params: dict) -> str:
    """One call through ``ToolRegistry.execute``; thread identity, the reply reminder and the path gate are faked."""
    from tools import filesystem_edit
    from tools.filesystem_edit import EditFileTool, MultiEditTool
    from tools.filesystem_gate import AuthorizedPath
    from tools.filesystem_rw import ReadFileTool
    from tools.registry import ToolRegistry

    async def authorized(*, path, **_kwargs):
        return AuthorizedPath(Path(path).resolve(), reviewed=False)

    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", authorized)

    registry = ToolRegistry()
    registry.register(EditFileTool(workspace=ws, allowed_dir=ws))
    registry.register(MultiEditTool(workspace=ws, allowed_dir=ws))
    registry.register(ReadFileTool(workspace=ws, allowed_dir=ws))

    async def _context(self):
        return {"id": _CUR, "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    return await registry.execute(name, params)


def _failed(result: str) -> None:
    assert reported_failure(result) is True
    assert is_error_result(result)


# --- closed files: the matcher's refusals ----------------------------------------


@pytest.mark.asyncio
async def test_an_edit_whose_old_string_matches_twice_reads_failed(workspace, monkeypatch):
    result = await _call(workspace, monkeypatch, "edit_file",
                         {"path": str(workspace / "notes.md"), "old_string": "one", "new_string": "1"})

    assert result.startswith("Warning: old_string appears 2 times.")  # the case the prefix rule got wrong
    _failed(result)
    assert _HINT not in result
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "one\ntwo\none\n"


@pytest.mark.asyncio
async def test_an_edit_whose_old_string_is_missing_still_reads_failed(workspace, monkeypatch):
    result = await _call(workspace, monkeypatch, "edit_file",
                         {"path": str(workspace / "notes.md"), "old_string": "three", "new_string": "3"})

    assert result.startswith("Error")
    _failed(result)
    assert _HINT in result


@pytest.mark.asyncio
async def test_a_multi_edit_whose_old_string_matches_twice_still_reads_failed(workspace, monkeypatch):
    result = await _call(workspace, monkeypatch, "multi_edit", {
        "path": str(workspace / "notes.md"), "edits": [{"old_string": "one", "new_string": "1"}],
    })

    assert result.startswith("Error: edit 1 old_string appears 2 times.")
    _failed(result)
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "one\ntwo\none\n"


def test_the_matcher_types_every_refusal_and_leaves_a_match_untyped():
    from doceditor.live_operation import TextEdit
    from tools.filesystem_match import match_edits

    twice = match_edits("one\none\n", (TextEdit("one", "1"),), "f.md", multi=False)
    missing = match_edits("one\n", (TextEdit("two", "2"),), "f.md", multi=False)
    applied = match_edits("one\ntwo\n", (TextEdit("two", "2"),), "f.md", multi=False)

    assert twice[0] is None and reported_failure(twice[1]) is True
    assert missing[0] is None and reported_failure(missing[1]) is True
    assert applied == ("one\n2\n", "Successfully edited f.md")
    assert reported_failure(applied[1]) is None


# --- PDFs: locked and damaged files ----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "text"), [("locked.pdf", _LOCKED), ("bad.pdf", _DAMAGED)])
@pytest.mark.parametrize("page", [None, 1])
async def test_a_pdf_that_cannot_be_opened_reads_failed(isolated_db, workspace, monkeypatch, name, text, page):
    from tests.doc_feedback_helpers import seed_thread
    from infra.database import get_db

    db = get_db()
    try:
        seed_thread(db, _CUR)
        db.commit()
    finally:
        db.close()
    params = {"path": str(workspace / name)} | ({"page": page} if page else {})

    result = await _call(workspace, monkeypatch, "read_file", params)

    assert result.startswith(text)  # what the agent reads is unchanged before the hint
    _failed(result)
    assert _HINT not in result


# --- live documents: the lane's refusals and unsettled outcomes -----------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("old", "first"), [("\n", "Warning: old_string appears 2 times."), ("zzz", "Error")])
async def test_a_live_edit_the_matcher_refuses_reads_failed(ownership_scope, tmp_path, monkeypatch, old, first):
    from doceditor.live_operation import TextEdit
    from doceditor.live_tools import write_live
    from tests.test_document_live_file_tools import opened

    manager, entry, context = await opened(ownership_scope, tmp_path, monkeypatch)
    try:
        result = await write_live(entry.live.path, context, producer="edit_file", edits=(TextEdit(old, "x"),),
                                  edit_path=str(entry.live.path))

        assert result.startswith(first)
        _failed(result)
        assert entry.live.text == "a b\nsecond\n"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_edit_file_on_a_live_document_returns_the_lane_refusal_still_typed(ownership_scope, tmp_path, monkeypatch):
    from tools.filesystem_edit import EditFileTool
    from tests.test_document_live_file_tools import opened

    manager, entry, context = await opened(ownership_scope, tmp_path, monkeypatch)
    try:
        result = await EditFileTool(workspace=ownership_scope["workspace"]).execute(
            path=str(entry.live.path), old_string="\n", new_string="x", **context)

        assert result.startswith("Warning: old_string appears 2 times.")
        assert reported_failure(result) is True  # section_writes.through and the tool pass it on unrebuilt
        assert entry.live.text == "a b\nsecond\n"
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["not_started", "pending"])
async def test_a_live_write_that_has_not_landed_keeps_an_untyped_parseable_receipt(
    ownership_scope, tmp_path, monkeypatch, outcome,
):
    """Not typed failed: a ``pending`` write can still land, and a failure hint would break the receipt's JSON."""
    from doceditor.live_tools import write_live
    from tests.test_document_live_file_tools import opened

    manager, entry, context = await opened(ownership_scope, tmp_path, monkeypatch)

    async def unsettled(_operation, *, cancel_event=None):
        return SimpleNamespace(outcome=outcome)

    monkeypatch.setattr(entry.lane, "submit", unsettled)
    try:
        result = await write_live(entry.live.path, context, producer="write_file", content="NEW")

        receipt = json.loads(result)
        assert receipt["outcome"] == outcome
        assert receipt["registry_managed"] is True
        assert reported_failure(result) is None
    finally:
        await manager.close()


# --- settlement: the stored row a reload and the display read -------------------

_TURN_ID = "file-tools-typed-turn"
_STEP, _CALL_ID = "file-tools-typed-step", "file-tools-typed-call"


def _native_step(name: str, arguments: dict):
    """One running native Turn whose Step declares one call of ``name``."""
    from core import step_handler
    from core.turn_core import TurnIdentity
    from infra import database
    from infra.queries import insert_message

    turn = TurnIdentity(_TURN_ID, 1)
    with database.write_transaction(None, scope="seed_file_tools_typed_failure_test") as db:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,created_at,updated_at) "
            f"VALUES ('{_CUR}','fixture-user','t','test/model','t','t')",
        )
        db.execute(
            "INSERT INTO active_turns "
            "(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
            f"VALUES ('{_TURN_ID}','{_CUR}',0,'test/model','running','t','fixture-boot')",
        )
        insert_message(_CUR, "user", "edit it", {"turn_id": _TURN_ID}, db=db)
        insert_message(_CUR, "assistant", "", {"turn_id": _TURN_ID, "llm_tool_calls": [{
            "id": _CALL_ID, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }]}, msg_id=_STEP, db=db)

    async def broadcast(_frame):
        return None

    handler = step_handler.StepHandler(_CUR, {"model": "test/model"}, broadcast, _TURN_ID)
    handler.bind_turn_identity(turn)
    handler.tool_step_id = _STEP
    handler.tool_calls = [{"id": _CALL_ID, "name": name, "args": json.dumps(arguments), "result": None}]
    return handler


def _stored_metadata() -> dict:
    from infra import database

    db = database.get_db()
    try:
        [row] = db.execute(
            "SELECT metadata FROM messages WHERE thread_id=? AND role='tool'", (_CUR,),
        ).fetchall()
    finally:
        db.close()
    return json.loads(row["metadata"])


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "params"), [
    ("edit_file", {"path": "notes.md", "old_string": "one", "new_string": "1"}),
    ("read_file", {"path": "locked.pdf"}),
])
async def test_the_stored_row_for_a_result_that_did_nothing_is_an_error(
    isolated_db, workspace, monkeypatch, name, params,
):
    from core import step_handler

    async def run_job(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(step_handler, "run_in_db", run_job)
    params = params | {"path": str(workspace / params["path"])}
    handler = _native_step(name, params)
    result = await _call(workspace, monkeypatch, name, params)
    assert not result.startswith("Error")  # the case the prefix rule got wrong

    portable = await handler.handle("tool_complete", {"id": _CALL_ID, "name": name, "result": result})

    metadata = _stored_metadata()
    assert metadata.get("is_error") is True
    assert metadata.get("is_error_from_tool") is True
    assert portable.is_error is True
