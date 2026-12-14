"""A pass-through proxy on the agent-browser daemon's own CDP connection, for real-Chrome tests that chase a stall (#3776).

The daemon's next command after a site clear has stalled with nothing in its debug log. This proxy sits between the
daemon and Chrome and keeps, per message, only its direction, id, method, session and whether it is an error: never
params or results. So a stall shows whether Chrome never answered the daemon's last request or answered one the
daemon then never acted on.

Temporary: delete with the #3776 diagnostics in the site-clear tests that use it.
"""
import asyncio
import collections
import itertools
import json
import time
import urllib.request
from http import HTTPStatus
from urllib.parse import urlsplit

import websockets
from websockets.asyncio.server import Server, serve


class CdpProxy:
    """Forwards every connection made to it to the Chrome endpoint learned by `route`, recording each message's shape."""

    def __init__(self, keep: int = 2000) -> None:
        self.start = time.monotonic()
        self.rows: collections.deque[str] = collections.deque(maxlen=keep)
        self._upstream: str | None = None
        self._server: Server | None = None
        self._port = 0
        self._ids = itertools.count(1)

    async def listen(self) -> None:
        server = await serve(self._handle, "127.0.0.1", 0, max_size=None, compression=None,
                             process_request=self._plain_request)
        self._server = server
        self._port = next(iter(server.sockets)).getsockname()[1]

    def route(self, endpoint: str) -> str:
        """The proxy's address for Chrome's `endpoint`, which becomes where its connections go."""
        parts = urlsplit(endpoint)
        self._upstream = f"{parts.scheme}://{parts.netloc}"
        return parts._replace(netloc=f"127.0.0.1:{self._port}").geturl()

    def mark(self, text: str) -> None:
        self.rows.append(f"{time.monotonic() - self.start:8.3f} {text}")

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _plain_request(self, connection, request):
        """Pass a plain HTTP read (the page list a caller resolves from the daemon's address) through to Chrome."""
        if request.headers.get("Upgrade", "").lower() == "websocket" or self._upstream is None:
            return None
        url = self._upstream.replace("ws://", "http://", 1) + request.path
        body = await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=10).read().decode())
        return connection.respond(HTTPStatus.OK, body)

    async def _handle(self, client) -> None:
        number = next(self._ids)
        path = client.request.path
        if self._upstream is None:
            self.mark(f"c{number} refused: no Chrome endpoint routed yet ({path[:40]})")
            return
        self.mark(f"c{number} open {path[:60]}")
        try:
            async with websockets.connect(self._upstream + path, max_size=None, compression=None) as chrome:
                pumps = [asyncio.create_task(self._pump(number, ">", client, chrome)),
                         asyncio.create_task(self._pump(number, "<", chrome, client))]
                done, pending = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    if task.exception() is not None:
                        self.mark(f"c{number} pump stopped: {type(task.exception()).__name__}")
        except Exception as exc:  # diagnostics only: the daemon sees its own connection fail
            self.mark(f"c{number} upstream failed: {type(exc).__name__}: {exc}")
        self.mark(f"c{number} closed")

    async def _pump(self, number: int, arrow: str, source, sink) -> None:
        async for raw in source:
            self._note(number, arrow, raw)
            await sink.send(raw)

    def _note(self, number: int, arrow: str, raw) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            self.mark(f"c{number} {arrow} (not JSON, {len(raw)} bytes)")
            return
        if not isinstance(message, dict):
            return
        parts = [f"c{number}", arrow]
        if "id" in message:
            parts.append(f"#{message['id']}")
        if "method" in message:
            parts.append(str(message["method"]))
        if isinstance(message.get("sessionId"), str):
            parts.append(f"s={message['sessionId'][:8]}")
        if "error" in message:
            parts.append(f"error={str((message['error'] or {}).get('message', ''))[:60]}")
        self.mark(" ".join(parts))
