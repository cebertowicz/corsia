"""Per-run GitHub HTTP transport for authenticated sandboxed scripts.

For a run whose approval names saved items, each answer is read whole, up to ``READ_WHOLE_LIMIT``,
uncompressed, and every saved value is hidden from its headers and body before the script gets it
(``script_blanking``). Any other run gets the answer streamed as it comes: it can hold no saved value,
and what it reads the agent can already read with its own ``gh``.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import h11
import httpx

from automation import script_blanking
from automation.script_tool_channel import REQUEST_LIMIT
from events.connectors.github_read_budget import ReadBudget, budget

logger = logging.getLogger(__name__)

_ALLOWED_HOSTS = frozenset({b"api.github.com", b"uploads.github.com"})
_HOP_HEADERS = frozenset({b"connection", b"transfer-encoding", b"content-length", b"host", b"authorization"})
#: The answer is read uncompressed, so neither side's encoding header passes through.
_ENCODING = frozenset({b"accept-encoding", b"content-encoding"})
#: How much of a request or an answer a forwarder reads whole. A request carrying a saved item must be read whole
#: to put the value in, and an answer to a run that names saved items must be read whole to hide every saved value
#: before the script gets it, so both need a memory bound. Basis: a design decision to reuse the tool channel's
#: ``REQUEST_LIMIT``, the one size a script already meets for what it sends CORSIA, so it meets the same bound both
#: ways. Past it the script gets a fixed 413 or 502 and can ask for less, for example one page at a time.
READ_WHOLE_LIMIT = REQUEST_LIMIT
_MIB = READ_WHOLE_LIMIT // (1024 * 1024)
OVER_RESPONSE = (f"The response is larger than {_MIB} MiB, so CORSIA withheld it. Ask for less, for example "
                 "one page of results at a time.\n").encode()
UNCHECKED = b"The response was withheld: CORSIA couldn't check it for saved values.\n"


async def _read_request(reader: asyncio.StreamReader, conn: h11.Connection):
    """Read the request headers, leaving its body for streaming."""
    while True:
        event = conn.next_event()
        if event is h11.NEED_DATA:
            data = await reader.read(65536)
            conn.receive_data(data)
            if not data:
                return None
        elif isinstance(event, h11.Request):
            return event
        elif isinstance(event, h11.ConnectionClosed):
            return None


def _has_body(request: h11.Request) -> bool:
    """Whether the request frames a body; a bodyless one must not go upstream chunked."""
    return any(name.lower() == b"transfer-encoding" or (name.lower() == b"content-length" and value != b"0")
               for name, value in request.headers)


async def _request_body(reader: asyncio.StreamReader, conn: h11.Connection):
    while True:
        event = conn.next_event()
        if event is h11.NEED_DATA:
            data = await reader.read(65536)
            conn.receive_data(data)
        elif isinstance(event, h11.Data):
            yield bytes(event.data)
        elif isinstance(event, h11.EndOfMessage):
            return
        elif isinstance(event, h11.ConnectionClosed):
            raise ValueError("request ended before its body")


def _github_target(request: h11.Request) -> tuple[bytes, str] | None:
    """The normalized GitHub host and origin-form target, or ``None`` for anything else."""
    hosts = [value.lower() for name, value in request.headers if name.lower() == b"host"]
    host = hosts[0] if len(hosts) == 1 else b""
    if host.endswith(b":443"):
        host = host[:-4]
    host = host.removesuffix(b".")
    target = request.target.decode("ascii")
    if target.startswith(("http://", "https://")):
        parsed = urlsplit(target)
        target = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
    if host not in _ALLOWED_HOSTS or not target.startswith("/"):
        return None
    return host, target


async def _reply(conn: h11.Connection, writer: asyncio.StreamWriter, status: int, message: bytes) -> None:
    writer.write(conn.send(h11.Response(status_code=status, headers=[
        (b"content-length", str(len(message)).encode()), (b"connection", b"close"),
    ])))
    if message:
        writer.write(conn.send(h11.Data(data=message)))
    writer.write(conn.send(h11.EndOfMessage()))
    await writer.drain()


async def _stream_back(conn: h11.Connection, writer: asyncio.StreamWriter, response: httpx.Response,
                       read_budget: ReadBudget) -> None:
    """Send the answer on as it comes, raw, as before saved items existed."""
    response_headers = [(name, value) for name, value in response.headers.raw
                        if name.lower() not in _HOP_HEADERS]
    response_headers.append((b"connection", b"close"))
    writer.write(conn.send(h11.Response(status_code=response.status_code, headers=response_headers)))
    forbidden_body = bytearray()
    async for chunk in response.aiter_raw():
        if response.status_code == 403:
            forbidden_body.extend(chunk)
        writer.write(conn.send(h11.Data(data=chunk)))
        await writer.drain()
    try:
        # The kept bytes are raw, so a gzip body is decoded by its own Content-Encoding first.
        parsed_body = httpx.Response(response.status_code, headers=response.headers,
                                     content=bytes(forbidden_body)).json() if forbidden_body else None
    except (ValueError, httpx.DecodingError):
        parsed_body = None
    read_budget.record(response.status_code, dict(response.headers), parsed_body)
    writer.write(conn.send(h11.EndOfMessage()))
    await writer.drain()


async def _hidden_back(conn: h11.Connection, writer: asyncio.StreamWriter, response: httpx.Response,
                       read_budget: ReadBudget) -> None:
    """Read the answer whole, up to the limit, and send it on with every saved value hidden."""
    content = bytearray()
    async for chunk in response.aiter_bytes():
        content.extend(chunk)
        if len(content) > READ_WHOLE_LIMIT:
            break
    try:
        parsed_body = json.loads(content) if response.status_code == 403 and content else None
    except ValueError:
        parsed_body = None
    read_budget.record(response.status_code, dict(response.headers), parsed_body)
    if len(content) > READ_WHOLE_LIMIT:
        await _reply(conn, writer, 502, OVER_RESPONSE)
        return
    try:
        hidden = await asyncio.to_thread(script_blanking.saved_values)
    except script_blanking.Unchecked:
        await _reply(conn, writer, 502, UNCHECKED)
        return
    raw = [(name, value) for name, value in response.headers.raw
           if name.lower() not in _HOP_HEADERS and name.lower() not in _ENCODING]
    # Hiding is CPU work over up to the limit; it runs off the event loop.
    body, response_headers = await asyncio.to_thread(
        lambda: (script_blanking.data(bytes(content), hidden),
                 [(name, script_blanking.data(value, hidden)) for name, value in raw]))
    response_headers += [(b"content-length", str(len(body)).encode()), (b"connection", b"close")]
    writer.write(conn.send(h11.Response(status_code=response.status_code, headers=response_headers)))
    if body:
        writer.write(conn.send(h11.Data(data=body)))
    writer.write(conn.send(h11.EndOfMessage()))
    await writer.drain()


async def _serve(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *,
    credential: Callable[[], str], transport: httpx.AsyncBaseTransport | None,
    read_budget: ReadBudget = budget, hide: bool = False,
) -> None:
    conn = h11.Connection(h11.SERVER)
    try:
        request = await _read_request(reader, conn)
        if request is None:
            return
        github = _github_target(request)
        if github is None:
            await _reply(conn, writer, 403, b"")
            return
        host, target = github
        if request.method in (b"GET", b"HEAD") and read_budget.blocked_until(low_priority=True) is not None:
            logger.warning("script GitHub forwarder deferred a read: the read budget is paused")
            await _reply(conn, writer, 429, b"GitHub reads are paused by the shared rate-limit budget\n")
            return
        headers = [(name, value) for name, value in request.headers
                   if (not hide or name.lower() not in _ENCODING)
                   and (name.lower() not in _HOP_HEADERS or name.lower() == b"content-length")]
        if hide:
            headers.append((b"accept-encoding", b"identity"))
        headers.append((b"authorization", b"token " + (await asyncio.to_thread(credential)).encode("utf-8")))
        url = "https://" + host.decode("ascii") + target
        # No per-request timeout, like `gh` itself: the run's own timeout cancels this task.
        async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                                     timeout=None) as client:
            async with client.stream(request.method.decode("ascii"), url, headers=headers,
                                     content=_request_body(reader, conn) if _has_body(request) else None) as response:
                await (_hidden_back if hide else _stream_back)(conn, writer, response, read_budget)
    except Exception as exc:  # The client gets fixed text, never request or credential details.
        # Only the exception type is logged: its message could carry the request or the credential.
        logger.warning("script GitHub forwarder request failed: %s", type(exc).__name__)
        if conn.our_state in (h11.IDLE, h11.SEND_RESPONSE):  # no answer started yet
            try:
                await _reply(conn, writer, 502, b"GitHub request failed\n")
            except (OSError, h11.LocalProtocolError):
                logger.debug("script GitHub forwarder: client gone before the failure reply")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


@asynccontextmanager
async def github_proxy(path: Path, credential: Callable[[], str], *,
                       transport: httpx.AsyncBaseTransport | None = None,
                       read_budget: ReadBudget = budget, hide: bool = False):
    """Serve GitHub requests until the associated script run exits; reads ask and feed
    ``read_budget``, the budget of the login ``credential`` belongs to. ``hide``: the run's approval
    names saved items, so each answer is read whole and its saved values hidden."""
    active: set[asyncio.Task] = set()

    def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(_serve(reader, writer, credential=credential, transport=transport,
                                         read_budget=read_budget, hide=hide))
        active.add(task)
        task.add_done_callback(active.discard)

    server = await asyncio.start_unix_server(connected, path=str(path))
    try:
        path.chmod(0o600)
        yield
    finally:
        server.close()
        await server.wait_closed()
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        path.unlink(missing_ok=True)
