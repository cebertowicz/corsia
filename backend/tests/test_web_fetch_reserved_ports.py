"""web_fetch keeps off the ports CORSIA reserves for its shared browser."""
import json

import httpx
import pytest

from host_access.browser_ports import RESERVED_PORTS
from tools import web
from tools.web import WebFetchTool

_REAL_CLIENT = httpx.AsyncClient


def _serve(monkeypatch, handler):
    """Answer every fetch from ``handler``; return the addresses that were really requested."""
    sent: list[str] = []

    def recording(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return handler(request)

    monkeypatch.setattr(web.httpx, "AsyncClient", lambda **kwargs: _REAL_CLIENT(
        transport=httpx.MockTransport(recording), **kwargs))
    return sent


def _page(_request):
    return httpx.Response(200, headers={"content-type": "text/plain"}, text="page")


@pytest.mark.asyncio
@pytest.mark.parametrize("port", RESERVED_PORTS)
async def test_a_reserved_port_is_refused_before_anything_is_sent(monkeypatch, port):
    sent = _serve(monkeypatch, _page)

    result = await WebFetchTool().execute(f"http://127.0.0.1:{port}/")

    body = json.loads(result)
    assert result.failed is True
    assert body["url"] == f"http://127.0.0.1:{port}/"
    assert body["error"] == (
        f"127.0.0.1:{port} was not fetched. CORSIA keeps port {port} for controlling its shared browser, so agents "
        "may not open it. Don't try it with another tool.")
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("address", [
    "http://localhost:6000/", "http://[::1]:6000/", "http://example.com:6000/", "https://example.com:6000/",
    "http://user:pass@example.com:6000/", "http://example.com:06000/",
    "http://example.com:\uff16\uff10\uff10\uff10/",
])
async def test_the_refusal_is_by_port_whatever_the_host(monkeypatch, address):
    sent = _serve(monkeypatch, _page)

    result = await WebFetchTool().execute(address)

    error = json.loads(result)["error"]
    assert result.failed is True and "keeps port 6000 for" in error
    assert "redirects" not in error  # the asked address is the refused one, however it was written
    assert "@" not in error  # the address is named without a user or password
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("port", [6000 + 65536, 6000 - 65536])
async def test_a_number_a_socket_would_cut_to_a_reserved_port_is_refused(monkeypatch, port):
    sent = _serve(monkeypatch, _page)

    result = await WebFetchTool().execute(f"http://example.com:{port}/")

    assert result.failed is True and f"keeps port {port} for" in json.loads(result)["error"]
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hops", [1, 3])
async def test_a_redirect_to_a_reserved_port_is_refused(monkeypatch, hops):
    def handler(request):
        step = int(request.url.path.strip("/") or 0) + 1
        target = "http://127.0.0.1:6000/" if step == hops else f"https://example.com/{step}"
        return httpx.Response(302, headers={"location": target})

    sent = _serve(monkeypatch, handler)

    result = await WebFetchTool().execute("https://example.com/")

    body = json.loads(result)
    assert result.failed is True and body["url"] == "https://example.com/"
    assert body["error"] == (
        "https://example.com/ redirects to 127.0.0.1:6000, which was not fetched. CORSIA keeps port 6000 for "
        "controlling its shared browser, so agents may not open it. Don't try this address with another tool.")
    assert len(sent) == hops and not any(":6000" in address for address in sent)


@pytest.mark.asyncio
async def test_a_redirect_on_the_same_host_names_the_asked_address_without_its_login(monkeypatch):
    sent = _serve(monkeypatch, lambda _request: httpx.Response(302, headers={"location": "//example.com:6000/b"}))

    result = await WebFetchTool().execute("http://someone@EXAMPLE.com:8080/a?b=c")

    assert result.failed is True and json.loads(result)["error"].startswith(
        "http://example.com:8080/a?b=c redirects to example.com:6000, which was not fetched.")
    assert len(sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["https://example.com/", "http://127.0.0.1:8080/", "http://192.168.1.1/"])
async def test_other_addresses_are_still_fetched(monkeypatch, address):
    sent = _serve(monkeypatch, _page)

    result = await WebFetchTool().execute(address)

    assert result.failed is False and json.loads(result)["text"] == "page"
    assert sent == [address]
