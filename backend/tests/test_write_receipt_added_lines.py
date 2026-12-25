"""A line another outcome adds to a write receipt never becomes part of the path.

The receipt's own block is the only place the observer reads a path from, so a standards line,
the dropped-banner note or any later line changes the reply and nothing else.
"""
from pathlib import Path

import pytest

from tools.file_write_receipt import BANNER_DROPPED_NOTE, write_success_path, write_success_result
from tools.standards_save_line import standards_save_line

PATH = Path("/work/space/doc.md")
RECEIPT = write_success_result(PATH, 12)
#: The line's four forms, the longest one listing every workflow name.
FORMS = [
    standards_save_line("ship", "agent", ["apply-feedback", "general-work", "ship", "tidy"]),
    standards_save_line("ship", "agent", ["apply-feedback", "general-work", "ship", "tidy"],
                        owner_ok=False),
    standards_save_line("shipp", "agent", ["apply-feedback", "general-work", "ship", "tidy"]),
    standards_save_line("shipp", "agent", None),
]


def test_a_bare_receipt_gives_its_path():
    assert write_success_path(RECEIPT) == PATH


def test_the_dropped_banner_note_is_not_the_path():
    assert write_success_path(f"{RECEIPT}\n\n{BANNER_DROPPED_NOTE}") == PATH


@pytest.mark.parametrize("line", FORMS)
def test_every_form_of_the_standards_line_is_not_the_path(line):
    assert write_success_path(f"{RECEIPT}\n\n{line}") == PATH


def test_two_added_lines_still_leave_the_path_alone():
    added = f"{RECEIPT}\n\n{FORMS[2]}\n\n{BANNER_DROPPED_NOTE}"
    assert write_success_path(added) == PATH


def test_what_is_not_a_receipt_gives_no_path():
    assert write_success_path("Error: nothing was written") is None
    assert write_success_path("Successfully wrote 12 bytes to notes/doc.md") is None


@pytest.fixture(autouse=True)
def _open_paths(monkeypatch):
    from tools import filesystem_edit, filesystem_rw, host_access_gate
    from tools.filesystem_gate import AuthorizedPath

    async def allow_file_action(**_kwargs):
        return host_access_gate.HostActionAuthorization()

    async def allow_file_path(*, params, **_kwargs):
        return AuthorizedPath(Path(params["path"]), reviewed=False)

    monkeypatch.setattr(host_access_gate, "authorize_host_action", allow_file_action)
    monkeypatch.setattr(filesystem_rw, "_resolve_path_for_action", allow_file_path)
    monkeypatch.setattr(filesystem_edit, "_resolve_path_for_action", allow_file_path)


def _own_standards(tmp_path, monkeypatch, name):
    """``(workspace, agent, path)``: a workspace with the ``ship`` workflow, one agent, its own file."""
    from registry import service as registry_service
    from tests.event_routing_helpers import mk_thread
    from tests.project_ref_helpers import select_workspace
    from tests.test_standards_save_reply import _skill

    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir(parents=True)
    _skill(workspace, "ship")
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [workspace])
    agent = mk_thread("receipt-agent")
    path = workspace / ".threads" / agent / "shared" / "standards" / f"{name}.md"
    path.parent.mkdir(parents=True)
    return workspace, agent, path


@pytest.mark.parametrize("name,shown", [
    ("ship", 'This file is a standard of your workflow "ship".'),
    ("shipp", "Nothing uses this name yet"),
])
async def test_the_observer_reads_the_path_from_the_receipts_own_block(
    name, shown, isolated_db, tmp_path, monkeypatch):
    """The real save, then the real observer on that exact reply: one row, for the file that exists."""
    from infra.database import get_db
    from tests.registry_helpers import artifact_rows_for_thread
    from tests.test_registry_observer import _handler, _native_call
    from tools.filesystem_rw import WriteFileTool

    workspace, agent, path = _own_standards(tmp_path, monkeypatch, name)
    reply = await WriteFileTool(workspace=workspace).execute(
        str(path), "Be careful.\n", _thread_id=agent, reason="A correction about care")
    assert shown in reply, reply

    await _native_call(
        _handler(agent), "write_file",
        {"path": str(path), "content": "Be careful.\n", "description": "Standards for shipping"}, reply)

    db = get_db()
    try:
        rows = artifact_rows_for_thread(db, agent)
    finally:
        db.close()
    assert len(rows) == 1, rows
    assert Path(rows[0]["path"]) == path
    assert "\n" not in (rows[0]["path"] or ""), rows
    assert "\n" not in (rows[0]["title"] or ""), rows