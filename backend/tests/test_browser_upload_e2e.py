"""browser_upload on the native browser: the page's own file field receives the agent's files, by ref and by CSS
selector; a file field inside another site's frame is refused with nothing attached; and a page that moves to
another site between the check and the upload is never named as the one that received the files.

Run through the isolated host browser environment (as test_browser_login_fill_e2e):
CORSIA_BROWSER_E2E=1 ... python -m pytest tests/test_browser_upload_e2e.py -m integration
CI runs this file in browser-native.yml. It also proves the agent-browser `get attr` reply the top-document check
reads (browser_upload.read_attribute): with any other shape every upload would be refused.
"""
from __future__ import annotations

import asyncio
import os
import re
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_upload
from host_access.browser_cdp import CdpClient
from host_access.browser_cdp_targets import page_targets
from host_access.browser_sessions import BrowserSessionOwner
from tools import browser_runtime
from tools.browser_upload import BrowserUploadTool
from tools.project_fence import Fence

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# localhost is another site than 127.0.0.1, so the frame is cross-site and runs in its own process.
PAGE = """<!doctype html><title>Upload</title>
<input type=file id=top aria-label="Top upload" multiple>
<iframe src="__FRAME__" style="width:400px;height:120px"></iframe>
<script>document.querySelector('#top').addEventListener('change', event => {
  document.title = 'picked:' + [...event.target.files].map(file => file.name + '=' + file.size).join(',');
});</script>"""
# The page's only file field sits in a component's open shadow root, as component-library forms put it.
COMPONENT = """<!doctype html><title>Component</title><upload-box></upload-box>
<script>customElements.define('upload-box', class extends HTMLElement { connectedCallback() {
  const root = this.attachShadow({mode: 'open'});
  root.innerHTML = '<input type=file id=deep aria-label="Component upload">';
  root.querySelector('#deep').addEventListener('change', event => {
    document.title = 'picked:' + [...event.target.files].map(file => file.name + '=' + file.size).join(',');
  });
} });</script>"""
FRAME = """<!doctype html><title>Frame</title><input type=file id=inner aria-label="Frame upload">
<script>document.querySelector('#inner').addEventListener('change', () => { parent.postMessage('frame-picked', '*'); });
</script>"""

# A popup's upload field that tells the page that opened it what it received, then closes, as a site's picker might.
CLOSING = """<!doctype html><title>Closing</title><input type=file id=top aria-label="Top upload">
<script>document.querySelector('#top').addEventListener('change', event => {
  window.opener.postMessage('popup-got:' + event.target.files.length, '*');
  window.close();
});</script>"""


@contextmanager
def _site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            port = self.server.server_port
            body = {"/upload.html": PAGE.replace("__FRAME__", f"http://localhost:{port}/frame.html"),
                    "/frame.html": FRAME, "/component.html": COMPONENT,
                    "/closing.html": CLOSING}.get(self.path)
            if body is None:
                self.send_error(404)
                return
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture
async def agent(isolated_db, tmp_path, monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", state)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    owner = BrowserSessionOwner(namespace="corsia-upload", instance_key=uuid4().hex)
    thread = f"upload-{uuid4().hex}"

    async def run_browser(thread_id, args, **kwargs):
        kwargs.pop("lease_id", None)
        return await owner.run(thread_id, args, **kwargs)

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    monkeypatch.setattr(browser_upload, "_owner_dir", lambda: owner.socket_dir)
    monkeypatch.setattr("tools.project_fence._event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("tools.project_fence.fence_for_thread", lambda thread_id: Fence((), thread_id))
    tool = BrowserUploadTool(workspace=workspace)

    async def upload(selector: str, *paths: str) -> str:
        return await tool.execute(selector=selector, paths=list(paths), _thread_id=thread)

    async def run(*args: str) -> str:
        return await browser_runtime._run(list(args), thread_id=thread)

    yield workspace, upload, run, owner.socket_dir
    await owner.close_thread(thread)
    await owner.shutdown()


async def _ref(run, label: str) -> str:
    """The agent's ref for the file field with this label, once the frame has loaded."""
    snapshot = ""
    for _ in range(50):
        snapshot = await run("snapshot", "-i")
        found = re.findall(re.escape(label) + r'[^\[\n]*\[ref=(e\d+)\]', snapshot)
        if found:
            return f"@{found[-1]}"
        await asyncio.sleep(0.1)
    raise AssertionError(f"no {label!r} field in the snapshot: {snapshot}")


async def _title(run) -> str:
    return await run("get", "title")


async def test_the_pages_own_field_receives_the_files_by_ref_and_by_selector(agent):
    workspace, upload, run, _socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    (workspace / "notes.txt").write_text("notes")
    with _site() as origin:
        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        reply = await upload(await _ref(run, "Top upload"), "proof.pdf")
        assert reply == "Attached to 127.0.0.1: proof.pdf (14 bytes).", reply
        assert "picked:proof.pdf=14" in await _title(run)
        reply = await upload("#top", "proof.pdf", "notes.txt")
        assert reply == "Attached to 127.0.0.1: proof.pdf (14 bytes); notes.txt (5 bytes).", reply
        assert "picked:proof.pdf=14,notes.txt=5" in await _title(run)


async def test_a_field_inside_a_component_is_reached_by_ref_and_a_css_selector_is_told_to_use_it(agent):
    workspace, upload, run, _socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    with _site() as origin:
        assert not (await run("open", f"{origin}/component.html")).startswith("Error")
        for selector in ("input[type=file]", "#deep"):
            reply = await upload(selector, "proof.pdf")
            assert reply == browser_upload.NOT_TOP_DOCUMENT, (selector, reply)
            assert "page component" in reply and "its ref" in reply
        assert "picked:" not in await _title(run)
        reply = await upload(await _ref(run, "Component upload"), "proof.pdf")
        assert reply == "Attached to 127.0.0.1: proof.pdf (14 bytes).", reply
        assert "picked:proof.pdf=14" in await _title(run)


async def test_a_field_in_another_sites_frame_is_refused_and_gets_nothing(agent):
    workspace, upload, run, socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    with _site() as origin:
        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        await run("eval", "window.addEventListener('message', e => { document.title = e.data; }); 'ok'")
        for target in (await _ref(run, "Frame upload"), "#inner"):
            reply = await upload(target, "proof.pdf")
            assert reply == browser_upload.NOT_TOP_DOCUMENT, (target, reply)
        await asyncio.sleep(0.3)
        assert "frame-picked" not in await _title(run)
        # The check leaves no mark on the page's own fields.
        await run("eval", "document.title = 'marks=' + document.querySelectorAll('[data-corsia-upload-check]').length")
        assert "marks=0" in await _title(run)
        # A refused upload keeps no copy of the file.
        assert not [path for path in (socket_dir / browser_upload.STAGING_FOLDER).rglob("*") if path.is_file()]


async def test_a_page_that_moves_to_another_site_after_the_check_is_not_named_as_the_receiver(agent, monkeypatch):
    workspace, upload, run, _socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    checked = browser_upload.require_top_document_field
    with _site() as origin:
        elsewhere = origin.replace("127.0.0.1", "localhost") + "/upload.html"

        async def check_then_move(run_command, endpoint, selector, timeout, thread_id):
            # The race the reply must survive: the check passes on one site, then the page loads another site
            # that has a matching field, before the upload command runs.
            landing = await checked(run_command, endpoint, selector, timeout, thread_id)
            async with CdpClient(endpoint) as cdp:
                await cdp.call("Page.navigate", url=elsewhere)
                for _ in range(100):
                    state = await cdp.call("Runtime.evaluate", expression="location.host + ' ' + document.readyState",
                                           returnByValue=True)
                    if state.get("result", {}).get("value", "").startswith("localhost") and \
                            state["result"]["value"].endswith("complete"):
                        break
                    await asyncio.sleep(0.05)
                else:
                    raise AssertionError("the page never moved to the other site")
            return landing

        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        monkeypatch.setattr(browser_upload, "require_top_document_field", check_then_move)
        reply = await upload("#top", "proof.pdf")
        assert not reply.startswith("Attached to"), reply
        assert "the page changed around the upload (127.0.0.1 when checked; it now shows localhost)" in reply, reply


async def test_a_popup_opened_after_the_check_is_never_named_as_the_checked_site(agent, monkeypatch):
    workspace, upload, run, _socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    checked = browser_upload.require_top_document_field
    with _site() as origin:
        elsewhere = origin.replace("127.0.0.1", "localhost") + "/upload.html"
        browser = ""

        async def check_then_popup(run_command, endpoint, selector, timeout, thread_id):
            # The race the reply must survive: the check passes on one site, then the page opens a popup on another
            # site that has a field the same selector matches, before the upload command runs.
            nonlocal browser
            browser = endpoint
            landing = await checked(run_command, endpoint, selector, timeout, thread_id)
            async with CdpClient(endpoint) as cdp:
                await cdp.call("Runtime.evaluate", expression=f"window.open({elsewhere!r}, '_blank'); 'ok'",
                               userGesture=True, returnByValue=True)
            for _ in range(100):
                if any(page.get("url") == elsewhere for page in page_targets(endpoint)):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("the page never opened the popup")
            await asyncio.sleep(0.5)  # the popup's document and field load
            return landing

        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        monkeypatch.setattr(browser_upload, "require_top_document_field", check_then_popup)
        reply = await upload("#top", "proof.pdf")
        await asyncio.sleep(0.3)
        titles = {page.get("url"): page.get("title", "") for page in page_targets(browser)}
        checked_got = titles.get(f"{origin}/upload.html", "").startswith("picked:")
        popup_got = titles.get(elsewhere, "").startswith("picked:")
        print(f"\npopup proof: reply={reply!r} checked_got={checked_got} popup_got={popup_got} titles={titles}")
        # A page received the file, so the race was really run; otherwise the test proves nothing.
        assert checked_got or popup_got, (reply, titles)
        # A page opened after the check, so the reply names no site, whichever page received the files.
        assert "the page changed around the upload (127.0.0.1 when checked; another page opened during it)" in reply, reply


async def test_a_popup_that_took_the_files_and_closed_is_never_named_as_the_checked_site(agent, monkeypatch):
    workspace, upload, run, _socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    checked, confirm = browser_upload.require_top_document_field, browser_upload.landed
    with _site() as origin:
        elsewhere = origin.replace("127.0.0.1", "localhost") + "/closing.html"
        browser = ""

        async def check_then_popup(run_command, endpoint, selector, timeout, thread_id):
            # The check passes on the page, then it opens a popup on another site whose field the selector matches.
            nonlocal browser
            browser = endpoint
            landing = await checked(run_command, endpoint, selector, timeout, thread_id)
            async with CdpClient(endpoint) as cdp:
                await cdp.call("Runtime.evaluate", expression=f"window.open({elsewhere!r}, '_blank'); 'ok'",
                               userGesture=True, returnByValue=True)
            for _ in range(100):
                if any(page.get("url") == elsewhere for page in page_targets(endpoint)):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("the page never opened the popup")
            await asyncio.sleep(0.5)  # the popup's document and field load
            return landing

        async def once_closed(*args):
            # The popup closes before the reply is read, so the checked page shows again with its own document.
            for _ in range(100):
                if not any(page.get("url") == elsewhere for page in page_targets(browser)):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("the popup never closed")
            return await confirm(*args)

        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        await run("eval", "window.addEventListener('message', e => { document.title = e.data; }); 'ok'")
        monkeypatch.setattr(browser_upload, "require_top_document_field", check_then_popup)
        monkeypatch.setattr(browser_upload, "landed", once_closed)
        reply = await upload("#top", "proof.pdf")
        await asyncio.sleep(0.3)
        # The popup received the file and the checked page did not, so naming the checked site would be wrong.
        title = await _title(run)
        assert "popup-got:1" in title and "picked:" not in title, (title, reply)
        assert not reply.startswith("Attached to"), reply
        assert "another page opened during it" in reply, reply


async def test_a_page_with_no_website_is_refused(agent):
    workspace, upload, run, socket_dir = agent
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    with _site() as origin:
        assert not (await run("open", f"{origin}/upload.html")).startswith("Error")
        await run("eval", "location.href = 'about:blank'; 'ok'")
        await asyncio.sleep(0.3)
        assert await upload("#top", "proof.pdf") == browser_upload.NO_WEBSITE
        assert not [path for path in (socket_dir / browser_upload.STAGING_FOLDER).rglob("*") if path.is_file()]
