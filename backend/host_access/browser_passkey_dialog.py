"""Keep Chrome's own passkey dialog off in a browser nobody can see (#5495).

When a page asks for a passkey, Chrome opens a dialog of its own and gives it every tap until the request ends. In a
hidden browser that dialog can't be seen or answered, so the page looked dead for as long as the site's own time limit.
With the dialog off, taps keep reaching the page, and the request ends at that limit with the error a site expects, so
the site can offer another way in. Passkeys can't be used there either way.

Chrome keeps the setting per page, and drops it when any connection to that page closes (measured on 152 and 159). CORSIA
opens and closes one for each tap or key in the pane, so ``CdpClient`` reports every close here and the setting is sent
again. A page that asks in the moment between the two still gets the dialog.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from host_access.browser_cdp import CdpClient

_hidden: dict[int | None, Callable[[], None]] = {}  # by the browser's CDP port, which its pages' addresses share


def connection_closed(endpoint: str) -> None:
    """A connection to this browser, or to one of its pages, has closed."""
    if told := _hidden.get(urlsplit(endpoint).port):
        told()


class PasskeyDialogOff:
    """The setting on every page of one hidden browser, sent on the page keeper's connection."""

    def __init__(self, endpoint: str) -> None:
        self._port = urlsplit(endpoint).port
        self._closed = asyncio.Event()  # closes that come together are answered once
        self._pages: set[str] = set()
        self._cdp: CdpClient | None = None
        self._sender: asyncio.Task[None] | None = None

    def start(self) -> None:
        _hidden[self._port] = self._closed.set
        self._sender = asyncio.create_task(self._send_again())

    async def stop(self) -> None:
        if _hidden.get(self._port) == self._closed.set:  # not one that has since started on the same port
            del _hidden[self._port]
        if self._sender is not None:
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)

    def connected(self, cdp: CdpClient) -> None:
        """The keeper's connection, made or made again: its sessions are new."""
        self._cdp = cdp
        self._pages.clear()

    async def attached(self, page: str) -> None:
        self._pages.add(page)
        await self._send(page)

    def detached(self, page: object) -> None:
        self._pages.discard(page)  # type: ignore[arg-type]

    async def _send(self, page: str) -> None:
        if self._cdp is not None:
            await self._cdp.send("WebAuthn.enable", session_id=page, enableUI=False)

    async def _send_again(self) -> None:
        while True:
            await self._closed.wait()
            self._closed.clear()
            for page in list(self._pages):
                with contextlib.suppress(Exception):  # the page or the keeper's connection has gone
                    await self._send(page)
