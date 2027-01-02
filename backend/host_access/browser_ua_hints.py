"""Fill the headless browser's version details (high-entropy client hints) on every page (#3897).

Headless Chrome is launched with a ``--user-agent`` switch so it doesn't announce ``HeadlessChrome``; the switch also
empties the version details a site can ask for (platform version, full version list, architecture), so the browser
claims desktop Chrome while leaving them blank. A headed Chrome fills them itself.

``PageKeeper`` holds one browser-level CDP connection for the life of a headless Chrome CORSIA launched. It
auto-attaches to every page (popups included) and, through each page, its cross-site frames, with
``waitForDebuggerOnStart``, and ``Emulation.setUserAgentOverride`` sets the user agent with its metadata on each. This
connection holds a cross-site frame until it has sent those details, and always releases it, even if setting them fails;
closing the connection releases it too. When another connection starts watching the page's frames meanwhile, Chrome ends
this connection's session for a held frame and refuses its release, yet the page still holds the frame: ``_answered``
lets it go. So with another connection attached, a frame's first script can run before the details are set.

A tab opened straight to an address is not held by Chrome (measured on 152 and 159): its first page is filled because
the override goes out on attach, before the page's response arrives. The override lasts only while this connection stays
attached, so the keeper stays open until the browser closes.

Under a page or frame the hold isn't limited to what the filter takes: Chrome also stops each dedicated worker and
worklet the page starts, and one the filter leaves out never runs (measured on 152, 158 and 159). It stops a service
worker as well once another connection attaches to all that opens under the page, as the agents' browser tool does on
every page. So the filter takes all of those too and the keeper lets them go at once, with no details set: workers
aren't covered. A shared worker runs without being attached, with or without that other connection.

In a hidden browser the same connection keeps Chrome's own passkey dialog off on every page (browser_passkey_dialog).

A shown window gets the same connection without either, for ``FrameWatch`` (browser_frame_watch), which sees
everything this connection attaches to and reads. If a connection FrameWatch uses drops while the browser runs, the
keeper connects again and attaches to every open page anew. It stops when it can't connect, as when the browser has
gone, or when a connection drops before Chrome has answered all it was asked about what is still open: what ended that
one could end each one after it too.

Chrome attaches this connection to the page a site clear reads in Chrome's settings as well, because its filter goes by
kind and not by address. The keeper lets go of that page at once, sends it nothing and keeps nothing about it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import platform
from typing import TYPE_CHECKING

import websockets

from host_access.browser_cdp import BROWSER_CALL_TIMEOUT, PAGE_PROBE_MAX_MESSAGE, CdpClient
from host_access.browser_cdp_targets import is_settings_page
from host_access.browser_passkey_dialog import PasskeyDialogOff

if TYPE_CHECKING:
    from host_access.browser_frame_watch import FrameWatch

log = logging.getLogger(__name__)
_PAGES = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True, "filter": [{"type": "page"}]}
# All that Chrome holds under a page or frame, so that each can be released: a kind left out here is held for good. The
# kinds excluded run when left out, so there is no need to attach to them.
_INSIDE = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True, "filter": [
    *({"type": kind, "exclude": True} for kind in ("browser", "tab", "page", "shared_worker")), {}]}
_SESSION_GONE = -32001  # Chrome's code for a request to a session it has ended
_BRANDS = "JSON.stringify(navigator.userAgentData ? navigator.userAgentData.brands : null)"
_PLATFORMS = {"Darwin": "macOS", "Linux": "Linux"}


def os_version(release: str) -> str:
    """The system's version as Chrome reports it: three numeric parts."""
    parts = [part for part in release.split(".") if part.isdigit()] or ["0"]
    return ".".join((parts + ["0", "0"])[:3])


def architecture(machine: str) -> str:
    return "arm" if machine.lower().startswith(("arm", "aarch")) else "x86"


def metadata(brands: list[dict], full_version: str) -> dict:
    """Chrome's own metadata for these low-entropy brands: a brand at the major version gets the full version."""
    major = full_version.split(".")[0]
    full_list = [{"brand": item["brand"], "version": full_version if item["version"] == major else f"{item['version']}.0.0.0"}
                 for item in brands]
    system = platform.system()
    release = platform.mac_ver()[0] if system == "Darwin" else platform.release()
    # The override replaces every field, so one left out reads blank: fullVersion and formFactors are set as a desktop
    # Chrome with its window shown reports them.
    return {"brands": brands, "fullVersionList": full_list, "fullVersion": full_version,
            "platform": _PLATFORMS.get(system, system), "platformVersion": os_version(release),
            "architecture": architecture(platform.machine()), "model": "", "mobile": False, "bitness": "64",
            "wow64": False, "formFactors": ["Desktop"]}


class _Connection(CdpClient):
    """Keeps each request Chrome has not answered yet, with the session it was sent to."""

    def __init__(self, endpoint: str) -> None:
        # A message can carry a whole data: address, far past the default cap, and one past the cap ends the connection.
        super().__init__(endpoint, max_size=PAGE_PROBE_MAX_MESSAGE)
        self.unanswered: dict[int, str | None] = {}

    async def send(self, method: str, *, session_id: str | None = None, **params: object) -> int:
        self.unanswered[self.next_request()] = session_id
        return await super().send(method, session_id=session_id, **params)


class PageKeeper:
    """One browser-level connection, attached to every page and frame of one Chrome.

    Given a user agent, it sets the version details on each. Given a FrameWatch, it hands over all it reads. In a hidden
    browser it keeps the passkey dialog off.
    """

    def __init__(self, cdp: _Connection, user_agent: str | None, details: dict, frames: FrameWatch | None = None,
                 dialog: PasskeyDialogOff | None = None) -> None:
        self._cdp, self._user_agent, self._details, self._frames, self._dialog = cdp, user_agent, details, frames, dialog
        self._reader: asyncio.Task[None] | None = None
        self._releases: dict[int, str] = {}  # each unanswered frame release: the session that frame attached under
        self._let_go: set[str] = set()  # the sessions on Chrome's settings page, whose messages are dropped
        self._caught_up = False  # Chrome has answered all this connection had asked of what is open, at least once

    @classmethod
    async def start(cls, endpoint: str, user_agent: str | None, frames: FrameWatch | None = None, *,
                    hidden: bool = False) -> PageKeeper | None:
        """Connect and attach before any agent opens a page; None (and no change) if the browser can't be read."""
        cdp, dialog = _Connection(endpoint), PasskeyDialogOff(endpoint) if hidden else None
        try:
            await cdp.__aenter__()
            details = await asyncio.wait_for(_read_details(cdp), BROWSER_CALL_TIMEOUT) if user_agent else {}
            keeper = cls(cdp, user_agent, details, frames, dialog)
            if dialog is not None:
                dialog.start()
            await keeper._attach()
        except BaseException as exc:
            if dialog is not None:
                await asyncio.shield(dialog.stop())
            with contextlib.suppress(Exception):
                await asyncio.shield(cdp.__aexit__())
            if frames is not None:
                frames.lost()
            if not isinstance(exc, Exception):
                raise  # A cancelled launch: the socket is closed, the launch's own cleanup runs.
            log.warning("browser page connection not made, so no %s (%s)", _uses(user_agent, frames, dialog), type(exc).__name__)
            return None
        keeper._reader = asyncio.create_task(keeper._run())
        return keeper

    async def _attach(self) -> None:
        """Attach to every page, now and later; those already open are attached, not held."""
        if self._frames is not None:
            self._frames.connected(self._cdp)
        if self._dialog is not None:
            self._dialog.connected(self._cdp)
        seen = len(self._cdp.attached)  # the throwaway page's attach is not one to fill
        await asyncio.wait_for(self._cdp.call("Target.setAutoAttach", **_PAGES), BROWSER_CALL_TIMEOUT)
        self._cdp.unanswered.clear()  # each one so far was waited for
        self._caught_up = False
        for target in self._cdp.attached[seen:]:
            await self._fill(target)

    async def _run(self) -> None:
        try:
            await self._keep()
        finally:
            if self._dialog is not None:  # nothing is left to send the setting on, or to read its answers
                await self._dialog.stop()

    async def _keep(self) -> None:
        await self._read()
        while self._frames is not None:
            self._frames.lost()
            if not self._caught_up:
                log.warning("browser page connection not made again, so no %s: it dropped before Chrome had answered all it asked",
                            _uses(self._user_agent, self._frames, self._dialog))
                return
            if not await self._reconnect():
                return
            await self._read()

    async def _reconnect(self) -> bool:
        """After the connection dropped. It fails at once when the browser itself has gone."""
        self._cdp, self._releases = _Connection(self._cdp.endpoint), {}
        try:
            await self._cdp.__aenter__()
            await self._attach()
        except Exception as exc:  # noqa: BLE001 - logged by type; the browser runs on without this connection
            log.info("browser page connection not made again (%s)", type(exc).__name__)
            if self._frames is not None:
                self._frames.lost()
            with contextlib.suppress(Exception):
                await asyncio.shield(self._cdp.__aexit__())
            return False
        log.info("browser page connection made again")
        return True

    async def stop(self) -> None:
        if self._dialog is not None:
            await self._dialog.stop()
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        with contextlib.suppress(Exception):
            await self._cdp.__aexit__()

    async def _fill(self, target: object, parent: str | None = None) -> None:
        """Set the details on an attached page or frame and watch its frames; always resume it if it was held.

        ``parent`` is the session a frame, worker or worklet attached under; a page has none. A worker or worklet is
        only resumed.
        """
        if not isinstance(target, dict) or not isinstance(session := target.get("sessionId"), str):
            return
        if is_settings_page(target.get("targetInfo") or {}):
            self._let_go.add(session)
            await self._cdp.send("Target.detachFromTarget", sessionId=session)
            return
        if parent is not None and (target.get("targetInfo") or {}).get("type") != "iframe":
            if target.get("waitingForDebugger"):  # refused only when it has ended, so there is nothing to follow up
                await self._cdp.send("Runtime.runIfWaitingForDebugger", session_id=session)
            return
        try:
            if self._user_agent:
                await self._cdp.send("Emulation.setUserAgentOverride", session_id=session,
                                     userAgent=self._user_agent, userAgentMetadata=self._details)
            if self._dialog is not None and parent is None:  # it holds for the page's frames too
                await self._dialog.attached(session)
            await self._cdp.send("Target.setAutoAttach", session_id=session, **_INSIDE)
            if self._frames is not None:
                await self._frames.attached(target, parent)
        finally:
            if target.get("waitingForDebugger"):
                release = await self._cdp.send("Runtime.runIfWaitingForDebugger", session_id=session)
                if parent is not None:
                    self._releases[release] = parent

    async def _answered(self, request: int, error: object) -> None:
        """Chrome's answer to one request. A frame release it refused as too late is made through the frame's parent."""
        parent = self._releases.pop(request, None)
        if not isinstance(error, dict):
            return
        # Id and numeric code only: an error's message can quote the request's params.
        log.debug("browser page connection: CDP request %s failed (%s)", request, error.get("code"))
        if parent is not None and error.get("code") == _SESSION_GONE:
            # Off lets go of every frame held under the parent; on attaches them again, not held, to be filled again.
            await self._cdp.send("Target.setAutoAttach", session_id=parent, autoAttach=False,
                                 waitForDebuggerOnStart=False, flatten=True)
            await self._cdp.send("Target.setAutoAttach", session_id=parent, **_INSIDE)

    async def _read(self) -> None:
        try:
            async for frame in self._cdp.socket:
                message = json.loads(frame)
                if message.get("sessionId") in self._let_go:
                    continue
                if message.get("method") == "Target.attachedToTarget":
                    await self._fill(message.get("params"), message.get("sessionId"))
                elif (request := message.get("id")) is not None:
                    self._cdp.unanswered.pop(request, None)
                    await self._answered(request, message.get("error"))
                elif message.get("method") == "Target.detachedFromTarget" and self._dialog is not None:
                    self._dialog.detached((message.get("params") or {}).get("sessionId"))
                if self._frames is not None and (message.get("params") or {}).get("sessionId") not in self._let_go:
                    await self._frames.message(message)
                    if message.get("method") == "Target.detachedFromTarget":
                        # What the page or frame, and each frame in it, was still asked won't be answered any more.
                        self._cdp.unanswered = {ident: session for ident, session in self._cdp.unanswered.items()
                                                if session is None or self._frames.attached_to(session)}
                self._caught_up |= not self._cdp.unanswered
                del message, frame
        except (websockets.WebSocketException, OSError):
            log.info("browser page connection closed")  # The browser closed, or the socket dropped.
        except Exception as exc:  # noqa: BLE001 - logged by type; the finally below releases what was held
            log.warning("browser page connection stopped, so no %s (%s)", _uses(self._user_agent, self._frames, self._dialog),
                        type(exc).__name__)
        finally:
            # Pages opened from now on aren't filled. Closing the connection releases any frame still held for it,
            # so a keeper that stopped reading never leaves a frame waiting.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._cdp.__aexit__())


def _uses(user_agent: str | None, frames: FrameWatch | None, dialog: PasskeyDialogOff | None) -> str:
    """What a browser goes without when it has no connection, for the log."""
    return " or ".join([*(["version details"] if user_agent else []), *(["watch on recorded sites' frames"] if frames else []),
                        *(["taps while a page waits for a passkey"] if dialog else [])])


async def _read_details(cdp: CdpClient) -> dict:
    """The metadata this Chrome would report headed, read from a throwaway page in a throwaway browser context.

    The page must be a secure context to have ``navigator.userAgentData``; a CDP-opened about:blank or data: page
    isn't (opaque origin), chrome://version is (measured on Chrome 152 and 159). It is opened with Page.navigate, which
    answers once the page is in place; a tab created straight at an address can be read while it is still blank.
    """
    context = (await cdp.call("Target.createBrowserContext"))["browserContextId"]
    try:
        target = (await cdp.call("Target.createTarget", url="about:blank", browserContextId=context))["targetId"]
        session = (await cdp.call("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]
        await cdp.call_in(session, "Page.navigate", url="chrome://version/")
        value = (await cdp.call_in(session, "Runtime.evaluate", expression=_BRANDS, returnByValue=True))["result"]["value"]
    finally:
        # Bounded on its own: after a timeout cancels the reads above, the caller's limit no longer covers this call.
        await asyncio.wait_for(cdp.call("Target.disposeBrowserContext", browserContextId=context), BROWSER_CALL_TIMEOUT)
    brands = json.loads(value)
    if not isinstance(brands, list) or not brands:
        raise ValueError("no brands")
    product = (await cdp.call("Browser.getVersion"))["product"]
    return metadata(brands, product.rsplit("/", 1)[-1])
