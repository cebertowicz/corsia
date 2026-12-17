"""browser_upload: only files the caller may read reach the browser, as backend-owned copies, and the reply names
each file, its size and the site.

The path gate is read_file's own (_resolve_path_for_action with the caller's project fence); these tests stand in
the fence and the browser command, and point the staging folder at a temporary one. The upload on real Chrome, and
the refusal of a field inside another site's frame, are in test_browser_upload_e2e.py.
"""
from __future__ import annotations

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
    ({"url": PAGE, "now": None, "opened": True}, "another page opened during it"),
])
async def test_a_page_that_changed_around_the_upload_names_no_site_as_the_receiver(setup, monkeypatch, landed, after):
    workspace, _other, staging, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return json.dumps(landed)

    monkeypatch.setattr(upload_tool, "_run", run)
    reply = await _upload(workspace, "@e1", "a.txt")
    assert not reply.startswith("Attached to")
    assert reply == (f"Attached a.txt (1 bytes), but the page changed around the upload (example.com when checked; "
                     f"{after}), so it isn't known which site received the files. Check the page before going on.")
    # The files may already be with a page, which reads them only when it sends them, so the copies stay.
    assert len(_copies(staging)) == 1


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
    """A stand-in page target: the main frame's document (loader and address) each getFrameTree reads."""

    def __init__(self, *documents: tuple[str, str]):
        self.documents = list(documents)
        self.evaluated = 0

    def __call__(self, _endpoint):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def call(self, method, **_params):
        if method == "Page.getFrameTree":
            loader, url = self.documents.pop(0) if len(self.documents) > 1 else self.documents[0]
            return {"frameTree": {"frame": {"loaderId": loader, "url": url}}}
        self.evaluated += 1
        return {"result": {"value": True}}


@pytest.mark.asyncio
async def test_a_page_with_no_website_is_refused_before_any_field_is_marked(monkeypatch, events):
    page = _Page(("L1", "about:blank"))
    monkeypatch.setattr(browser_upload, "CdpClient", page)
    monkeypatch.setattr(browser_upload, "emit_product_event",
                        lambda category, action, **kwargs: events.append((action, kwargs["properties"])))

    async def run(*_args):
        raise AssertionError("no field is read on a page with no website")

    with pytest.raises(browser_upload.BrowserSessionError) as refused:
        await browser_upload.require_top_document_field(run, "ws://page", "@e1", 5, THREAD)
    assert f"Error: {refused.value}" == browser_upload.NO_WEBSITE
    assert page.evaluated == 0
    assert events == [("agent_upload_refused", {"reason": "no_website"})]


@pytest.mark.asyncio
@pytest.mark.parametrize(("after", "expected"), [
    (("L1", PAGE + "#done"), {"url": PAGE}),
    (("L2", "https://other.test/next"), {"url": PAGE, "now": "https://other.test/next"}),
    (("", ""), {"url": PAGE, "now": ""}),
])
async def test_the_upload_names_the_checked_document_only_while_it_is_still_showing(monkeypatch, after, expected):
    opened = []
    page = _Page(after)

    def client(endpoint):
        opened.append(endpoint)
        return page

    monkeypatch.setattr(browser_upload, "CdpClient", client)
    landed = await browser_upload.landed(browser_upload.Landing("L1", PAGE, "ws://checked"),
                                         browser_upload.PagesOpened(False))
    assert json.loads(landed) == expected
    # Read on the checked page's own target, never a page resolved from agent-browser's address, which can guess.
    assert opened == ["ws://checked"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("opened", "expected"), [
    (True, {"url": PAGE, "now": None, "opened": True}),
    (None, {"url": PAGE, "now": None}),
])
async def test_a_page_opened_during_the_upload_or_an_unwatched_upload_confirms_nothing(monkeypatch, opened, expected):
    def never_read(_endpoint):
        raise AssertionError("the checked page can't confirm an upload another page may have taken")

    monkeypatch.setattr(browser_upload, "CdpClient", never_read)
    # The checked page's own document is unchanged, as when a popup took the files and closed again (#3849).
    landed = await browser_upload.landed(browser_upload.Landing("L1", PAGE, "ws://checked"),
                                         browser_upload.PagesOpened(opened))
    assert json.loads(landed) == expected


@pytest.mark.asyncio
async def test_a_page_that_cant_be_read_after_the_upload_confirms_nothing(monkeypatch):
    def unreachable(_endpoint):
        raise OSError("connection refused")

    monkeypatch.setattr(browser_upload, "CdpClient", unreachable)
    landed = await browser_upload.landed(browser_upload.Landing("L1", PAGE, "ws://checked"),
                                         browser_upload.PagesOpened(False))
    assert json.loads(landed) == {"url": PAGE, "now": None}


class _Browser:
    """A stand-in browser connection: Chrome's replies to target discovery, then to the closing getTargets."""

    def __init__(self, replayed: list[str], created: list[str], *, fail_at: str | None = None):
        self.replayed, self.created, self.fail_at = replayed, created, fail_at
        self.queue: list[str] = []
        self.sent: list[str] = []
        self.closed = False
        self.socket = self

    def __call__(self, endpoint):
        assert endpoint == "ws://browser"
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.closed = True

    async def send(self, method, **_params):
        self.sent.append(method)
        if method == self.fail_at:
            raise OSError("connection reset")
        request = len(self.sent)
        targets = self.replayed if method == "Target.setDiscoverTargets" else self.created
        self.queue += [json.dumps({"method": "Target.targetCreated",
                                   "params": {"targetInfo": {"targetId": target, "type": kind}}})
                       for target, kind in (item.split(":") for item in targets)]
        self.queue.append(json.dumps({"id": request, "result": {}}))
        return request

    async def recv(self):
        return self.queue.pop(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("created", "fail_at", "expected"), [
    (["popup:page"], None, True),
    (["frame:iframe", "worker:service_worker"], None, False),
    ([], None, False),
    ([], "Target.setDiscoverTargets", None),
    (["popup:page"], "Target.getTargets", None),
])
async def test_the_watch_counts_only_a_page_opened_after_it_started(monkeypatch, created, fail_at, expected):
    browser = _Browser(["checked:page", "other:page"], created, fail_at=fail_at)

    async def endpoint(run, _refusal):
        assert run is _runs_nothing
        return "ws://browser"

    monkeypatch.setattr(browser_upload, "CdpClient", browser)
    monkeypatch.setattr(browser_upload, "browser_endpoint", endpoint)
    async with browser_upload.watch_pages(_runs_nothing, active=True) as pages:
        assert pages.opened is None
    # Pages already open when it started are replayed before discovery answers and never count as opened.
    assert pages.opened is expected
    assert browser.closed


@pytest.mark.asyncio
async def test_no_watch_runs_for_another_command(monkeypatch):
    def never_opened(_endpoint):
        raise AssertionError("only an upload watches for pages")

    monkeypatch.setattr(browser_upload, "CdpClient", never_opened)
    async with browser_upload.watch_pages(_runs_nothing, active=False) as pages:
        pass
    assert pages.opened is None


async def _runs_nothing(*_args):  # the session's command runner; only the watch hands it to the endpoint read
    raise AssertionError("no command runs here")
