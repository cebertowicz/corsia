"""A page's "Choose file" answered from the pane (#2852), on real Chrome: the dialog is intercepted and reported,
and the person's files land on the field that asked.

The Chrome cases run only when CORSIA_TEST_CHROME names a Chrome or Chromium binary, like test_browser_shown_real.
"""
import asyncio
import io
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_executables, browser_file_chooser
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_frame_password_real import _chrome

CHROME = os.environ.get("CORSIA_TEST_CHROME", "")
needs_chrome = pytest.mark.skipif(not (CHROME and os.access(CHROME, os.X_OK)), reason="set CORSIA_TEST_CHROME to a Chrome binary")
PAGE = (b"<html><body style='margin:0'><label>Proof <input id=one type=file accept=.pdf></label>"
        b"<label>Extra <input id=many type=file multiple></label></body></html>")


@contextmanager
def _site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/form.html"
    finally:
        server.shutdown()


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_executables, "runtime_root", lambda: tmp_path)
    browser_file_chooser._waiting.clear()
    yield tmp_path / "pane-uploads"
    browser_file_chooser._waiting.clear()


async def _press(endpoint: str, element: str) -> None:
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call("Runtime.evaluate", expression=f"document.getElementById('{element}').click()", userGesture=True)


async def _names(endpoint: str, element: str) -> list[str]:
    async with browser_cdp.CdpClient(endpoint) as cdp:
        result = await cdp.call("Runtime.evaluate", returnByValue=True,
                                expression=f"[...document.getElementById('{element}').files].map(f => f.name + ':' + f.size)")
    return result["result"]["value"]


async def _chooser(endpoint: str, element: str, reports: list[dict], watcher: asyncio.Task) -> dict:
    count = len(reports)
    for tick in range(100):
        if len(reports) > count:
            return reports[-1]
        if len(reports) == count and tick % 10 == 0:
            await _press(endpoint, element)
        assert not watcher.done(), watcher.exception()
        await asyncio.sleep(0.1)
    raise AssertionError(f"Chrome reported no file chooser for {element}")


@needs_chrome
@pytest.mark.asyncio
async def test_a_pressed_file_field_is_reported_and_receives_the_persons_files(uploads):
    reports: list[dict] = []
    with _site() as url, _chrome(url) as endpoint:
        watcher = asyncio.create_task(browser_file_chooser.watch("thread-a", endpoint, reports.append))
        try:
            single = await _chooser(endpoint, "one", reports, watcher)
            assert single["type"] == "file_chooser" and single["multiple"] is False
            assert single["domain"] == "127.0.0.1" and single["accept"] == ".pdf"
            assert single["field"]["width"] > 0 and single["field"]["height"] > 0
            names = await browser_file_chooser.attach("thread-a", single["id"], [("../proof of address.pdf", io.BytesIO(b"%PDF-1"))])
            assert names == ["proof of address.pdf"]
            assert await _names(endpoint, "one") == ["proof of address.pdf:6"]
            # The field took its files, so the same chooser can't set them again.
            with pytest.raises(BrowserSessionError):
                await browser_file_chooser.attach("thread-a", single["id"], [("again.pdf", io.BytesIO(b"x"))])

            several = await _chooser(endpoint, "many", reports, watcher)
            assert several["multiple"] is True
            names = await browser_file_chooser.attach("thread-a", several["id"], [("a.txt", io.BytesIO(b"1")), ("a.txt", io.BytesIO(b"22"))])
            assert names == ["a.txt", "a.txt"]
            assert await _names(endpoint, "many") == ["a.txt:1", "a.txt:2"]
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
    assert any(uploads.rglob("a.txt"))
    browser_file_chooser.session_ended("thread-a")
    assert not any(uploads.rglob("*.txt")) and not any(uploads.rglob("*.pdf"))


@pytest.mark.asyncio
async def test_a_chooser_that_is_not_waiting_or_a_second_file_for_a_single_field_is_refused(uploads):
    browser_file_chooser._waiting["thread-b"] = browser_file_chooser.Chooser("right", "ws://127.0.0.1:9/none", 7, False)
    with pytest.raises(BrowserSessionError, match=r"isn’t waiting for a file\. Press its button"):
        await browser_file_chooser.attach("thread-b", "wrong", [("a.txt", io.BytesIO(b"1"))])
    with pytest.raises(BrowserSessionError, match=r"isn’t waiting for a file\. Press its button"):
        await browser_file_chooser.attach("thread-c", "right", [("a.txt", io.BytesIO(b"1"))])
    with pytest.raises(ValueError):
        await browser_file_chooser.attach("thread-b", "right", [("a.txt", io.BytesIO(b"1")), ("b.txt", io.BytesIO(b"2"))])
    assert not uploads.exists() or not any(uploads.rglob("*.txt"))
