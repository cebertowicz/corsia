"""The sign-in requests a saved-login fill watches after its submit, by id and start time only.

Moved from browser_login_page. A sign-in form in a frame of another site sends from that frame's own renderer, so
the page's own Network events never show it: the watch attaches to each frame target as it does to the page and
counts its requests too. Nothing here reads a URL beyond its host, or any body.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import websockets

from host_access.browser_cdp import CdpClient
from host_access.browser_domain import registrable_domain

# Request kinds that carry a sign-in; the rest (images, styles, long-lived streams) don't decide when it settled.
_SIGN_IN_REQUESTS = frozenset({"Document", "XHR", "Fetch", "Other"})
_QUIET_NETWORK = {"maxPostDataSize": 0, "maxResourceBufferSize": 0, "maxTotalBufferSize": 0}
_FOLLOW = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True}


class Requests:
    """The page's sign-in requests, by id and start time only, never URL or body. Only those started at or after
    the submit count: one the page started before it (its own polling or a stream) neither holds nor makes the
    result. `seen` is how many started after the submit.

    A sign-in request is a POST to the saved site's registrable domain: the form sends nowhere else (find_form
    refuses another site and a GET form). Analytics, captcha and other sites' calls, and the page's own reads,
    neither hold the result nor make it 'rejected'. Only that comparison is kept from a request's URL.
    """

    def __init__(self, site_domain: str, document: str = "") -> None:
        self.site_domain = site_domain
        self.document = document  # The fill page's main-frame loader id, or "".
        self.seen = 0
        self._open: dict[str, tuple[float, str]] = {}  # By request id: its start time and the loader that sent it.
        self._answered: set[str] = set()  # Open requests whose response has arrived (its body may still be coming).
        self._submitted: float | None = None
        self._task: asyncio.Task | None = None
        self._cdp: CdpClient | None = None

    def submitted(self, now: float) -> None:
        """The form is submitted now (the event loop's clock, as `note` is given)."""
        self._submitted = now

    def _since_submit(self, started: float) -> bool:
        return self._submitted is not None and started >= self._submitted

    def open_since_submit(self, visit: str = "") -> bool:
        """Whether a sign-in request started at or after the submit is still open.

        `visit` is the main frame's document now. Once that is no longer the fill page's own document, a request
        the fill page sent whose response has arrived no longer holds the result: Chrome may never report the end
        of the body of a script's request whose page has moved on (a sign-in sent by fetch that then goes to the
        next page), which would hold the result until the settle limit. One with no response yet still holds it,
        since its server hasn't answered. A navigation's own request carries the new document's loader id, and a
        frame's request its frame's, so neither is let go by this.
        """
        left = bool(self.document) and bool(visit) and visit != self.document
        return any(self._since_submit(started)
                   and not (left and loader == self.document and request in self._answered)
                   for request, (started, loader) in self._open.items())

    def note(self, message: dict, now: float) -> None:
        method, params = message.get("method"), message.get("params") or {}
        request = params.get("requestId") if isinstance(params, dict) else None
        if not isinstance(request, str):
            return
        if method == "Network.requestWillBeSent" and params.get("type") in _SIGN_IN_REQUESTS and self._to_site(params):
            self.seen += self._since_submit(now)
            loader = params.get("loaderId")
            self._open[request] = (now, loader if isinstance(loader, str) else "")
        elif method == "Network.responseReceived" and request in self._open:
            self._answered.add(request)
        elif method in {"Network.loadingFinished", "Network.loadingFailed"}:
            self._open.pop(request, None)
            self._answered.discard(request)

    def _to_site(self, params: dict) -> bool:
        sent = params.get("request")
        if not isinstance(sent, dict) or not isinstance(sent.get("url"), str) or sent.get("method") != "POST":
            return False
        try:
            host = urlsplit(sent["url"]).hostname
        except ValueError:
            return False
        return host is not None and host != "" and registrable_domain(host) == self.site_domain

    async def start(self, endpoint: str) -> None:
        self._cdp = cdp = await CdpClient(endpoint).__aenter__()
        await cdp.call("Network.enable", **_QUIET_NETWORK)
        # Chrome reports every frame target already there before it answers; a later one arrives in _read.
        await cdp.call("Target.setAutoAttach", **_FOLLOW)
        seen = 0
        while seen < len(cdp.attached):  # a frame's own auto-attach can report frames nested in it
            target, seen = cdp.attached[seen], seen + 1
            if (session := _frame_session(target)) is not None:
                await cdp.call_in(session, "Network.enable", **_QUIET_NETWORK)
                await cdp.call_in(session, "Target.setAutoAttach", **_FOLLOW)
        self._task = asyncio.create_task(self._read(cdp))

    async def _read(self, cdp: CdpClient) -> None:
        clock = asyncio.get_running_loop().time
        try:
            async for frame in cdp.socket:
                message = json.loads(frame)
                self.note(message, clock())
                if message.get("method") == "Target.attachedToTarget":
                    if (session := _frame_session(message.get("params"))) is not None:
                        await cdp.send("Network.enable", session_id=session, **_QUIET_NETWORK)
                        await cdp.send("Target.setAutoAttach", session_id=session, **_FOLLOW)
                del message, frame
        except (websockets.WebSocketException, OSError, ValueError):
            return

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._cdp is not None:
            await self._cdp.__aexit__()


def _frame_session(target: object) -> str | None:
    """The session id of an attached frame target, or None for anything else."""
    if not isinstance(target, dict) or (target.get("targetInfo") or {}).get("type") != "iframe":
        return None
    session = target.get("sessionId")
    return session if isinstance(session, str) and session else None
