"""Web extraction remains correct when several callers parse concurrently."""
import asyncio
import json
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tools import web
from tools.web import WebFetchTool


def test_concurrent_html_extraction_preserves_each_document():
    tool = WebFetchTool()
    documents = [
        f"<html><head><title>Title {i}</title></head><body>"
        f"<article><p>Distinct content {i} " + "word " * 80 + "</p></article></body></html>"
        for i in range(8)
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda doc: tool._extract_html(doc, "markdown"), documents))
    for i, result in enumerate(results):
        assert f"Title {i}" in result
        assert f"Distinct content {i}" in result


@pytest.mark.parametrize("fail", [False, True])
def test_document_released_under_parse_lock(monkeypatch, fail):
    import readability

    released = []

    class Document:
        def __init__(self, content):
            weakref.finalize(self, lambda: released.append(web._HTML_PARSE_LOCK._is_owned()))

        def summary(self):
            if fail:
                raise ValueError("parse failed")
            return "<p>body</p>"

        def title(self):
            return "Title"

    monkeypatch.setattr(readability, "Document", Document)
    if fail:
        with pytest.raises(RuntimeError, match="parse failed"):
            WebFetchTool()._extract_html("html", "text")
    else:
        assert WebFetchTool()._extract_html("html", "text") == "# Title\n\nbody"
    assert released == [True]


@pytest.mark.asyncio
async def test_fetch_keeps_loop_responsive_while_another_thread_holds_parse_lock(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><title>Example</title><p>Body</p></html>",
                                  request=httpx.Request("GET", url))

    monkeypatch.setattr(web.httpx, "AsyncClient", Client)
    held, release = threading.Event(), threading.Event()

    def hold_lock():
        with web._HTML_PARSE_LOCK:
            held.set()
            release.wait(timeout=3)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert held.wait(timeout=2)
    try:
        task = asyncio.create_task(WebFetchTool().execute("https://example.com"))
        await asyncio.sleep(0.1)
        assert not task.done(), "event loop stalled until the parse lock was released"
        release.set()
        result = json.loads(await task)
        assert result["extractor"] == "readability"
    finally:
        release.set()
        holder.join(timeout=4)
