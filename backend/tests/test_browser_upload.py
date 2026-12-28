"""browser_upload: only files the caller may read reach the browser, as backend-owned copies, and the reply names
each file, its size and the site.

The path gate is read_file's own (_resolve_path_for_action with the caller's project fence); these tests stand in
the fence and the browser command, and point the staging folder at a temporary one. The upload on real Chrome, and
the refusal of a field inside another site's frame, are in test_browser_upload_e2e.py.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

# The gate binds sandbox_config.is_path_allowed by name on first import; import it here so no test below makes it
# keep a patched copy for later files (as test_file_tools_project_fence).
import tools.host_access_gate  # noqa: F401
from host_access import browser_cli, browser_upload
from tools import browser_upload as upload_tool
from tools.browser_upload import BrowserUploadTool
from tools.project_fence import Fence, FencedRoot

THREAD = "upload-caller"
PAGE = "https://shop.example.com/checkout"
LANDED = json.dumps({"url": PAGE})


@pytest.fixture
def events() -> list[tuple[str, dict]]:
    """The product events the tool emitted, as (action, properties)."""
    return []


@pytest.fixture
def setup(tmp_path, monkeypatch, events):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other = tmp_path / "other-project"
    other.mkdir()
    staging = tmp_path / "sock"
    staging.mkdir(mode=0o700)
    calls: list[list[str]] = []

    async def run(args, **_kwargs):
        calls.append(list(args))
        return LANDED if args[0] == "upload" else "ok"

    monkeypatch.setattr(browser_upload, "_owner_dir", lambda: staging)
    monkeypatch.setattr(upload_tool, "_run", run)
    monkeypatch.setattr(upload_tool, "emit_product_event",
                        lambda category, action, **kwargs: events.append((action, kwargs["properties"])))
    monkeypatch.setattr("tools.project_fence._event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("tools.project_fence.fence_for_thread",
                        lambda thread_id: Fence((FencedRoot(other, "project"),), thread_id))
    return workspace, other, staging, calls


async def _upload(workspace: Path, selector: str, *paths: str) -> str:
    return await BrowserUploadTool(workspace=workspace).execute(selector=selector, paths=list(paths), _thread_id=THREAD)


def _copies(staging: Path) -> list[Path]:
    return [path for path in staging.rglob("*") if path.is_file()]


def _uploads(calls) -> list[list[str]]:
    return [call for call in calls if call and call[0] == "upload"]


@pytest.mark.asyncio
async def test_files_are_copied_out_of_reach_and_the_reply_names_each_file_its_size_and_the_site(setup, events):
    workspace, _other, staging, calls = setup
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    (workspace / "docs").mkdir()
    (workspace / "docs" / "proof.pdf").write_bytes(b"x" * 2048)

    reply = await _upload(workspace, "@e12", "proof.pdf", str(workspace / "docs" / "proof.pdf"))

    assert reply == "Attached to example.com: proof.pdf (14 bytes); proof.pdf (2 KB)."
    [command] = _uploads(calls)
    assert command[:2] == ["upload", "@e12"]
    copies = [Path(path) for path in command[2:]]
    # Absolute paths to copies in the backend's own folder, never the agent's files; same names never collide.
    assert all(path.is_absolute() and path.is_relative_to(staging) for path in copies)
    assert len(set(copies)) == 2 and [path.name for path in copies] == ["proof.pdf", "proof.pdf"]
    assert [path.read_bytes() for path in copies] == [b"%PDF-1.4 proof", b"x" * 2048]
    assert str(workspace) not in reply
    assert events == [("agent_upload_attached", {"files": 2})]


@pytest.mark.asyncio
async def test_the_site_is_the_one_the_upload_itself_checked_with_no_address_read_beforehand(setup):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")
    assert await _upload(workspace, "#file", "a.txt") == "Attached to example.com: a.txt (1 bytes)."
    # No separate address read that the page could move away from before the upload.
    assert [call[0] for call in calls] == ["upload"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("landed", "after"), [
    ({"url": PAGE, "now": "https://other.test/next"}, "it now shows other.test"),
    ({"url": PAGE, "now": None}, "what it shows now couldn't be read"),
])
async def test_a_page_that_changed_as_the_files_were_attached_says_so(setup, monkeypatch, landed, after):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return json.dumps(landed)

    monkeypatch.setattr(upload_tool, "_run", run)
    reply = await _upload(workspace, "@e1", "a.txt")
    assert not reply.startswith("Attached to")
    assert reply == (f"Attached a.txt (1 bytes) to the field checked on example.com, but the page changed as they "
                     f"were attached ({after}). Check the page before going on.")
    # The files may already be with a page, which reads them only when it sends them, so the copies stay.
    assert len(_copies(staging)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    "The browser isn't set up on this computer yet.",
    "{}",
    json.dumps({"url": 5}),
    json.dumps({"url": PAGE, "now": 5}),
    json.dumps({"success": True, "data": {"url": PAGE}}),
    "",
    "Error: the browser stopped.",
])
async def test_a_result_that_isnt_the_upload_checks_own_never_reads_as_an_attach_or_a_changed_page(
        setup, monkeypatch, events, result):
    # Only attach() answers with the checked page's landing. Any other result doesn't confirm an attach: an error
    # is passed on as it came, and anything else says the files may not be attached (#3830).
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return result

    monkeypatch.setattr(upload_tool, "_run", run)
    reply = await _upload(workspace, "@e1", "a.txt")
    if result.startswith("Error"):
        assert reply == result
    else:
        assert reply.startswith("Error: the browser's answer to the upload isn't one that confirms")
        assert "Check the file field" in reply and "page changed" not in reply
        if result:
            assert reply.endswith(f"The browser answered: {result}")
        else:
            assert "answered" not in reply
    assert not _copies(staging) and not events


@pytest.mark.asyncio
async def test_a_note_after_the_result_is_kept(setup, monkeypatch):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return f"{LANDED}\nNote: a later line"

    monkeypatch.setattr(upload_tool, "_run", run)
    assert await _upload(workspace, "@e1", "a.txt") == "Attached to example.com: a.txt (1 bytes).\nNote: a later line"


@pytest.mark.asyncio
async def test_a_file_in_another_project_is_refused(setup, events):
    workspace, other, _staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    reply = await _upload(workspace, "@e1", str(other / "secret.pdf"))
    assert reply.startswith("Error: nothing was uploaded.") and "outside your scope" in reply
    assert not _uploads(calls)
    assert events == [("agent_upload_refused", {"reason": "out_of_scope"})]


@pytest.mark.asyncio
async def test_a_link_out_of_scope_is_refused(setup):
    workspace, other, _staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    (workspace / "looks-local.pdf").symlink_to(other / "secret.pdf")
    reply = await _upload(workspace, "@e1", "looks-local.pdf")
    assert reply.startswith("Error: nothing was uploaded.")
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_file_swapped_for_a_link_after_the_check_is_refused(setup, monkeypatch):
    workspace, other, staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    target = workspace / "proof.pdf"
    target.write_bytes(b"proof")
    real = upload_tool._resolve_path_for_action

    async def check_then_swap(**kwargs):
        authorized = await real(**kwargs)
        target.unlink()
        target.symlink_to(other / "secret.pdf")
        return authorized

    monkeypatch.setattr(upload_tool, "_resolve_path_for_action", check_then_swap)
    reply = await _upload(workspace, "@e1", "proof.pdf")
    assert reply == "Error: nothing was uploaded. Not a regular file you can read: proof.pdf"
    assert not _uploads(calls)
    assert not [path for path in staging.rglob("*") if path.is_file()]


@pytest.mark.asyncio
async def test_a_directory_is_refused(setup):
    workspace, *_rest, calls = setup
    (workspace / "folder").mkdir()
    reply = await _upload(workspace, "@e1", "folder")
    assert reply.startswith("Error: nothing was uploaded.")
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_named_pipe_is_refused_without_waiting_for_a_writer(setup):
    workspace, *_rest, calls = setup
    os.mkfifo(workspace / "pipe")
    reply = await _upload(workspace, "@e1", "pipe")
    assert reply == "Error: nothing was uploaded. Not a regular file you can read: pipe"
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_missing_file_stops_the_whole_upload_and_keeps_no_copy(setup):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")
    reply = await _upload(workspace, "@e1", "a.txt", "missing.txt")
    assert reply == "Error: nothing was uploaded. File not found: missing.txt"
    assert not _uploads(calls)
    assert not _copies(staging)


@pytest.mark.asyncio
async def test_a_failed_upload_keeps_no_copy(setup, monkeypatch):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return "Error: the field isn't there"

    monkeypatch.setattr(upload_tool, "_run", run)
    assert await _upload(workspace, "@e1", "a.txt") == "Error: the field isn't there"
    assert len(_uploads(calls)) == 1 and not _copies(staging)


@pytest.mark.asyncio
async def test_a_copy_the_backend_cannot_make_is_not_blamed_on_the_agents_file(setup, monkeypatch, caplog):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")

    def full_disk(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(browser_upload, "stage", full_disk)
    reply = await _upload(workspace, "@e1", "a.txt")
    assert reply.startswith("Error: nothing was uploaded. The file couldn't be copied for the browser")
    assert "a.txt" not in reply
    assert "could not copy a file for the browser" in caplog.text
    assert not _uploads(calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", ["-p", "--headers", "", "  "])
async def test_a_selector_that_could_be_read_as_a_flag_is_refused(setup, selector):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")
    reply = await _upload(workspace, selector, "a.txt")
    assert reply == "Error: browser_upload needs the file field's ref or selector."
    assert not calls


def test_copies_go_when_the_browser_closes(setup):
    workspace, _other, staging, _calls = setup
    source = workspace / "a.txt"
    source.write_text("a")
    staged = browser_upload.stage(THREAD, os.open(source, os.O_RDONLY), "a.txt")
    kept = browser_upload.stage("another-thread", os.open(source, os.O_RDONLY), "a.txt")
    assert staged.copy.read_text() == "a" and staged.size == 1
    browser_upload.drop_thread(THREAD)
    assert not staged.copy.exists() and kept.copy.exists()


def test_a_stopped_backends_copies_go_with_its_dead_session_sweep_and_a_live_ones_stay(tmp_path, monkeypatch):
    from host_access import browser_orphan, browser_owner_lock

    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    source = tmp_path / "a.txt"
    source.write_text("a")
    copies = {}
    for name in ("dead-owner", "live-owner"):
        owner = root / name
        owner.mkdir(mode=0o700)
        (owner / browser_owner_lock.LOCK_NAME).touch(mode=0o600)
        monkeypatch.setattr(browser_upload, "_owner_dir", lambda owner=owner: owner)
        copies[name] = browser_upload.stage(THREAD, os.open(source, os.O_RDONLY), "a.txt").copy
    live_lock = browser_owner_lock.acquire(root / "live-owner", create=False)
    try:
        browser_orphan.close_dead_sessions(root / "own", root=root)
    finally:
        browser_owner_lock.release(live_lock)
    assert not (root / "dead-owner" / browser_upload.STAGING_FOLDER).exists()
    assert copies["live-owner"].read_text() == "a"


@pytest.mark.asyncio
async def test_a_link_left_in_place_of_the_staging_folder_is_never_written_through(setup, tmp_path):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (staging / browser_upload.STAGING_FOLDER).symlink_to(elsewhere)
    reply = await _upload(workspace, "@e1", "a.txt")
    assert reply.startswith("Error: nothing was uploaded. The file couldn't be copied for the browser")
    assert not list(elsewhere.iterdir()) and not _uploads(calls)


def test_staging_folders_are_private(setup):
    workspace, _other, staging, _calls = setup
    source = workspace / "a.txt"
    source.write_text("a")
    staged = browser_upload.stage(THREAD, os.open(source, os.O_RDONLY), "a.txt")
    for folder in (staging / browser_upload.STAGING_FOLDER, staged.copy.parent.parent, staged.copy.parent):
        assert folder.stat().st_mode & 0o777 == 0o700


def test_a_cleanup_that_fails_is_logged(setup, monkeypatch, caplog):
    def refuse(_path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(browser_upload.shutil, "rmtree", refuse)
    browser_upload.drop_thread(THREAD)
    assert "browser upload copies could not be removed for a closed browser: PermissionError" in caplog.text


@pytest.mark.parametrize(("stdout", "value"), [
    ('{"success": true, "data": "tok"}', "tok"),
    ('{"success": true, "data": {"value": "tok"}}', "tok"),
    ('{"success": true, "data": {"result": "tok"}}', "tok"),
    ('{"success": true, "data": null}', None),
    ('{"success": false, "data": "tok"}', None),
])
def test_the_mark_is_read_back_only_from_a_successful_read(stdout, value):
    result = browser_cli.CommandResult(returncode=0, stdout=stdout, stderr="")
    assert browser_upload.read_attribute(result) == value


def test_an_agent_that_loads_the_browser_pack_is_pointed_to_browser_upload():
    from tools.browser_actions import BrowserClickTool
    from tools.catalog import pack_members, tool_pack

    pack = tool_pack("browser_upload")
    assert "browser_upload" not in pack_members()["browser"]
    assert "browser_click" in pack_members()["browser"]
    description = BrowserClickTool.description
    assert "browser_upload" in description
    assert f"in the {pack} pack" in description


class _Page:
    """A stand-in page connection: each getFrameTree reads the next document, the mark is read from the marking
    call, and the attach is recorded with the order of every call."""

    def __init__(self, *documents: tuple[str, str], unreadable_after_attach: bool = False, gone: str = "",
                 hangs: str = ""):
        self.documents = list(documents)
        self.unreadable_after_attach = unreadable_after_attach
        self.gone = gone
        self.hangs = hangs
        self.calls: list[str] = []
        self.marked = ""
        self.attached: dict = {}

    def __call__(self, endpoint):
        assert endpoint == "ws://checked"
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def call(self, method, **params):
        expression = params.get("expression", "")
        self.calls.append("mark" if "setAttribute" in expression else "unmark" if "removeAttribute" in expression
                          else "field" if "getAttribute" in expression else method)
        if method == "Page.getFrameTree":
            if self.attached and self.unreadable_after_attach:
                raise OSError("connection reset")
            loader, url = self.documents.pop(0) if len(self.documents) > 1 else self.documents[0]
            return {"frameTree": {"frame": {"loaderId": loader, "url": url}}}
        if self.calls[-1] == self.gone:  # the document went away before this call
            raise browser_upload.BrowserSessionError("This page couldn't be checked")
        if self.calls[-1] == self.hangs:  # the renderer stopped answering
            await asyncio.Event().wait()
        if method == "DOM.setFileInputFiles":
            self.attached = params
            return {}
        if self.calls[-1] == "mark":
            self.marked = json.loads(expression[expression.rindex("(") + 1:-1])
        if self.calls[-1] == "field":
            wanted = json.loads(expression[expression.rindex("(") + 1:-1])
            if wanted == f"{self.marked} 1":
                return {"result": {"type": "object", "subtype": "node", "objectId": "field-1"}}
            return {"result": {"type": "object", "subtype": "null", "value": None}}
        return {"result": {"value": True}}


def _reads(page: _Page, read: str | None):
    """agent-browser's `get attr` for the target: the second field's mark, a stranger's value, or nothing."""
    async def run(args, _timeout):
        assert args[:2] == ("get", "attr")
        value = f"{page.marked} 1" if read == "ours" else read
        return browser_cli.CommandResult(0, json.dumps({"success": True, "data": {"value": value}}), "")
    return run


@pytest.fixture
def refusals(monkeypatch, events):
    monkeypatch.setattr(browser_upload, "emit_product_event",
                        lambda category, action, **kwargs: events.append((action, kwargs["properties"])))
    return events


@pytest.mark.asyncio
async def test_a_page_with_no_website_is_refused_before_any_field_is_marked(monkeypatch, refusals):
    page = _Page(("L1", "about:blank"))
    monkeypatch.setattr(browser_upload, "CdpClient", page)

    async def run(*_args):
        raise AssertionError("no field is read on a page with no website")

    with pytest.raises(browser_upload.BrowserSessionError) as refused:
        await browser_upload.attach(run, "ws://checked", "@e1", ["/copies/a.txt"], 5, THREAD)
    assert f"Error: {refused.value}" == browser_upload.NO_WEBSITE
    assert page.calls == ["Inspector.enable", "Page.getFrameTree"]
    assert refusals == [("agent_upload_refused", {"reason": "no_website"})]


@pytest.mark.asyncio
async def test_the_files_go_to_the_marked_field_on_the_checked_connection_after_the_marks_are_gone(monkeypatch):
    page = _Page(("L1", PAGE))
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "isolated_context", _context)
    result = await browser_upload.attach(_reads(page, "ours"), "ws://checked", "@e2", ["/copies/a.txt"], 5, THREAD)
    assert json.loads(result) == {"url": PAGE}
    # The field the agent's target carries the mark of is taken on the checked page's own connection, and the files
    # are attached to it there, never by agent-browser, which follows a popup (#3849).
    assert page.attached == {"files": ["/copies/a.txt"], "objectId": "field-1"}
    assert page.calls == ["Inspector.enable", "Page.getFrameTree", "mark", "field", "unmark", "DOM.setFileInputFiles", "Page.getFrameTree"]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [None, "not-ours 1", "x"])
async def test_a_target_without_this_checks_mark_is_refused_and_gets_nothing(monkeypatch, refusals, read):
    page = _Page(("L1", PAGE))
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "isolated_context", _context)
    with pytest.raises(browser_upload.BrowserSessionError) as refused:
        await browser_upload.attach(_reads(page, read), "ws://checked", "#inner", ["/copies/a.txt"], 5, THREAD)
    assert f"Error: {refused.value}" == browser_upload.NOT_TOP_DOCUMENT
    assert not page.attached and "unmark" in page.calls
    assert refusals == [("agent_upload_refused", {"reason": "not_top_document"})]


@pytest.mark.asyncio
@pytest.mark.parametrize(("after", "unreadable", "expected"), [
    (("L1", PAGE + "#done"), False, {"url": PAGE}),
    (("L2", "https://other.test/next"), False, {"url": PAGE, "now": "https://other.test/next"}),
    (("", ""), False, {"url": PAGE, "now": ""}),
    (("L1", PAGE), True, {"url": PAGE, "now": None}),
])
async def test_the_result_names_what_shows_after_the_attach_if_the_document_changed(monkeypatch, after, unreadable,
                                                                                     expected):
    page = _Page(("L1", PAGE), after, unreadable_after_attach=unreadable)
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "isolated_context", _context)
    result = await browser_upload.attach(_reads(page, "ours"), "ws://checked", "@e2", ["/copies/a.txt"], 5, THREAD)
    assert json.loads(result) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["field", "unmark", "DOM.setFileInputFiles"])
async def test_a_field_whose_document_went_away_before_the_attach_reports_nothing_uploaded(monkeypatch, refusals,
                                                                                           gone):
    page = _Page(("L1", PAGE), gone=gone)
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "isolated_context", _context)
    with pytest.raises(browser_upload.BrowserSessionError) as refused:
        await browser_upload.attach(_reads(page, "ours"), "ws://checked", "@e2", ["/copies/a.txt"], 5, THREAD)
    assert f"Error: {refused.value}" == browser_upload.PAGE_CHANGED
    assert not page.attached
    assert refusals == [("agent_upload_refused", {"reason": "page_changed"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("hangs", ["field", "DOM.setFileInputFiles"])
async def test_taking_the_field_and_attaching_end_at_the_command_timeout_as_agent_browsers_upload_did(monkeypatch,
                                                                                                      refusals, hangs):
    page = _Page(("L1", PAGE), hangs=hangs)
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "isolated_context", _context)
    with pytest.raises(browser_upload.BrowserSessionError) as busy:
        await asyncio.wait_for(
            browser_upload.attach(_reads(page, "ours"), "ws://checked", "@e2", ["/copies/a.txt"], 0.05, THREAD), 5)
    assert str(busy.value) == browser_cli.BROWSER_BUSY
    assert "unmark" in page.calls and not refusals


async def _context(_cdp) -> int:
    return 7
