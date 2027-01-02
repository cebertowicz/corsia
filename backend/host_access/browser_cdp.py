"""CDP operations used by the single owned browser-session command path."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Mapping, Sequence, cast
from urllib.parse import urlparse

import websockets

from host_access import browser_cli, browser_cdp_frames, browser_cdp_input, browser_own_open, browser_passkey_dialog, browser_shown
from host_access.browser_cdp_box import border_rect
from host_access.browser_cdp_targets import page_targets, ran_script
from host_access.browser_display_secret import DisplaySecrets
from host_access.browser_protocol import data_field
from host_access.browser_session_state import BrowserSessionError, CdpCallError, PageCrashed

RunCommand = Callable[[Sequence[str], float], Awaitable[browser_cli.CommandResult]]
log = logging.getLogger(__name__)
# Every CDP socket's logger: outside the logging tree and above CRITICAL, so no frame ever reaches a log.
SILENT = logging.Logger("corsia.cdp-socket", logging.CRITICAL + 1)
# The CDP plain-text search matches tag names, attribute names and values, and text, in every
# in-process document and in open and closed shadow roots; the probe keeps only password inputs.
_PASSWORD_SEARCH = "password"
_PASSWORD_AUTOCOMPLETE = {"current-password", "new-password"}
# One browser-wide call (Storage.getCookies/setCookies, Target.getTargets) is answered by the browser
# process, not a page, so a stuck tab can't hold it; a live browser answers in milliseconds even with
# thousands of cookies. Past 5 s the browser itself isn't answering and the caller gives up on it.
BROWSER_CALL_TIMEOUT = 5.0
# The page check's own message cap (#3392). One DOM.setChildNodes for a long list carries every row: measured on
# Chrome 152, 323-362 bytes a row (12,000 to 100,000 rows, 0- and 40-character attributes). 400 bytes x 160,000
# rows covers any list a person works through; a page past it closes the socket (1009) and stays refused.
PAGE_PROBE_MAX_MESSAGE = 400 * 160_000
# How long page_endpoint waits for each thing it asks: at most this for the browser's address, and twice this for its script and the
# open tabs' answers before and after it, together.
PAGE_QUESTION_TIMEOUT = 10.0


@dataclass(frozen=True)
class PasswordProbe:
    """The guarded page visit and visible/shown/present password-node identities, never values or text.

    ``target`` is the page target probed, so a probe of another tab never settles the step open on this one.
    ``shown_nodes`` (browser_shown): visible ones the person can see; the step decides on them, the guard on visible.
    """

    visit: str
    host: str
    visible_nodes: frozenset[int]
    target: str = ""
    present_nodes: frozenset[int] = field(kw_only=True)
    shown_nodes: frozenset[int] = field(kw_only=True)
    address: str = field(default="", kw_only=True)  # The main frame's document digest (browser_own_open), or "".


class CdpClient:
    """Small request/response CDP client; the session owner supplies its endpoint."""

    def __init__(self, endpoint: str, *, max_size: int | None = 2**20, open_timeout: float | None = 3,
                 logger: logging.Logger | None = None) -> None:
        self.endpoint = endpoint
        self._max_size, self._open_timeout = max_size, open_timeout
        # Silent unless a caller passes a logger, so websocket frame contents never reach a log.
        self._logger = logger or SILENT
        self._next_id = 0
        self.session_id: str | None = None
        self.parents: dict[int, int] = {}
        self.found: dict[int, object] = {}
        self._session_parents: dict[str, dict[int, int]] = {}
        # Every Target.attachedToTarget seen, with the session it attached under (parentSessionId).
        self.attached: list[dict] = []
        self.detached: set[object] = set()
        # The sessions that asked for Inspector events, and whether one of them has crashed since or had before.
        self.inspected: set[str | None] = set()
        self.crashed = False

    def session_parents(self, session_id: str) -> dict[int, int]:
        return self._session_parents.setdefault(session_id, {})

    def next_request(self) -> int:
        """The id of the next send, for a reader that must know its answer before send returns."""
        return self._next_id + 1

    async def send(self, method: str, *, session_id: str | None = None, **params: object) -> int:
        """Send one command without reading its response; the caller's reader receives it."""
        if method == "Inspector.enable":
            self.inspected.add(session_id)
        self._next_id += 1
        message: dict[str, object] = {"id": self._next_id, "method": method, "params": params}
        if session_id is not None:
            message["sessionId"] = session_id
        await self.socket.send(json.dumps(message))
        return self._next_id

    async def call(self, method: str, **params: object) -> dict:
        return await self.call_in(None, method, **params)

    async def call_in(self, session_id: str | None, method: str, **params: object) -> dict:
        """One command on the page's session (None) or a flattened child session on this connection."""
        request_id = await self.send(method, session_id=session_id, **params)
        while True:
            self.require_attached(session_id)
            response = json.loads(await self.socket.recv())
            if response.get("id") != request_id:
                self._event(response)
                continue
            result = response.get("result")
            if "error" in response or not isinstance(result, dict):
                code = (error := response["error"] if isinstance(response.get("error"), dict) else {}).get("code")
                # Method, id and numeric code only: an error's message can quote the request's params.
                log.debug("CDP %s (id %s) failed with code %s", method, request_id, code if isinstance(code, int) else None)
                raise CdpCallError("This page couldn't be checked", str(error.get("message", "")))
            return result

    async def call_many(self, session_id: str | None, method: str, params: list[dict]) -> list[dict | None]:
        """Send `method` once per entry of `params`, then read every reply in one pass; None where one failed.

        Chrome answers in order on one connection, so a batch costs about one round trip rather than one per
        command. Events read meanwhile are handled exactly as call_in handles them, and a failed entry is
        logged as call_in logs one; it does not fail the batch, since one node's error says nothing about
        the others.
        """
        pending: dict[int, int] = {}
        for index, one in enumerate(params):
            pending[await self.send(method, session_id=session_id, **one)] = index
        results: list[dict | None] = [None] * len(params)
        while pending:
            self.require_attached(session_id)
            response = json.loads(await self.socket.recv())
            reply_id = response.get("id")
            if not isinstance(reply_id, int) or reply_id not in pending:
                self._event(response)
                continue
            index = pending.pop(reply_id)
            error, result = response.get("error"), response.get("result")
            if error is not None or not isinstance(result, dict):
                code = error.get("code") if isinstance(error, dict) else None
                # Method, id and numeric code only, as call_in: an error's message can quote the request's params.
                log.debug("CDP %s (id %s) failed with code %s", method, reply_id, code if isinstance(code, int) else None)
                continue
            results[index] = result
        return results

    def require_attached(self, session_id: str | None) -> None:
        """Fail a question Chrome will send no answer to: its frame has gone, or a page or frame that asked for Inspector
        events has crashed. After a crash every question here fails, so no failed read is taken for a hidden field.

        Only a frame search reads `session_parents`. A caller that asks for neither keeps its own time limit.
        """
        if self.crashed:
            raise PageCrashed(browser_cdp_frames.PAGE_CHECK_FAILED)
        if session_id in self.detached and session_id in self._session_parents:
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)

    def _event(self, event: dict) -> None:
        params, origin = event.get("params", {}), event.get("sessionId")
        if event.get("method") == "Target.attachedToTarget" and isinstance(params, dict):
            self.attached.append({**params, "parentSessionId": origin})
        elif event.get("method") == "Target.detachedFromTarget" and isinstance(params, dict):
            self.detached.add(params.get("sessionId"))
        elif event.get("method") == "Inspector.targetCrashed" and origin in self.inspected:
            self.crashed = True
        elif event.get("method") == "DOM.setChildNodes" and isinstance(params, dict):
            parents = self.parents if origin is None else self.session_parents(str(origin))
            parent = params.get("parentId")
            if isinstance(parent, int):
                for child in params.get("nodes", []):
                    node_id = child.get("nodeId")
                    if isinstance(node_id, int):
                        parents[node_id] = parent

    async def __aenter__(self) -> CdpClient:
        self.socket = await websockets.connect(self.endpoint, max_size=self._max_size, open_timeout=self._open_timeout,
                                                close_timeout=1, logger=self._logger)
        return self

    async def __aexit__(self, *_: object) -> None:
        try:
            await self.socket.close()
        finally:
            browser_passkey_dialog.connection_closed(self.endpoint)


async def page_password_probe(endpoint: str, known: Mapping[str, frozenset[int]]) -> PasswordProbe:
    """Find visible password inputs on the page target, preserving this visit's reveal-toggle nodes (AR3).

    ``known`` maps each guarded visit to its password nodes; only those of the page's own visit apply.

    It covers the top document, in-process (same-origin) frames, open and closed shadow roots, and every
    out-of-process (cross-origin) frame (browser_cdp_frames keys their nodes). It transfers the matching nodes and
    the accessibility nodes near each (browser_display_secret), which can be most of a page and are not kept.
    A field in a frame is visible (or shown) only while each frame element above it is.
    """
    async with CdpClient(endpoint, max_size=PAGE_PROBE_MAX_MESSAGE) as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        frame = await cdp.call("Page.getFrameTree")
        loader, host = loader_id(frame), main_host(frame)
        # A node seen on an earlier visit can still resolve to a box after the page navigates away,
        # which would report a password field the new page does not have.
        known_here = known.get(loader, frozenset())
        current, documents = await browser_cdp_frames.search_page(cdp, _password_inputs, _visible)
        visible = await browser_cdp_frames.shown_keys(documents, current | known_here, _visible)
        shown = await browser_cdp_frames.shown_keys(
            await browser_cdp_frames.shown_documents(documents, visible, test := browser_shown.Shown()), visible, test)
        await browser_cdp_frames.hear_crash(cdp)  # Fails if the page or a frame crashed during the reads above.
        return PasswordProbe(loader, host, visible, endpoint, present_nodes=frozenset(current), shown_nodes=shown,
                             address=browser_own_open.page_address(frame))


async def _password_inputs(cdp: browser_cdp_frames.Session) -> set[int]:
    # Search results are pushed against this session's document, so it is requested first, without children.
    await cdp.call("DOM.getDocument", depth=0)
    search = await cdp.call("DOM.performSearch", query=_PASSWORD_SEARCH, includeUserAgentShadowDOM=False)
    search_id, count = search.get("searchId"), protocol_int(search.get("resultCount"))
    try:
        found = (await cdp.call("DOM.getSearchResults", searchId=search_id, fromIndex=0, toIndex=count)
                 if count else {})
    finally:
        await cdp.call("DOM.discardSearchResults", searchId=search_id)
    inputs, secrets_shown = set(), DisplaySecrets(cdp)
    for node_id in found.get("nodeIds", []):
        node = (await cdp.call("DOM.describeNode", nodeId=protocol_int(node_id), depth=0)).get("node", {})
        if _is_password_input(node) and not await secrets_shown.holds(node):
            inputs.add(field := protocol_int(node.get("backendNodeId")))
            cdp.found[field] = node_id
    await secrets_shown.done()
    return inputs


def _is_password_input(node: dict) -> bool:
    """`input[type=password]` or an input whose autocomplete names a password."""
    if str(node.get("nodeName", "")).upper() != "INPUT":
        return False
    flat = node.get("attributes") or []
    attributes = {str(name).lower(): str(value).strip().lower() for name, value in zip(flat[::2], flat[1::2])}
    return (attributes.get("type") == "password"
            or bool(_PASSWORD_AUTOCOMPLETE & set(attributes.get("autocomplete", "").split())))


async def dispatch_mouse_event(endpoint: str, event: dict) -> None:
    """Send one pane pointer or wheel event through the same CDP target as keys."""
    event_type = event.get("eventType")
    x, y = event.get("x"), event.get("y")
    if (event_type not in {"mouseMoved", "mousePressed", "mouseReleased", "mouseWheel"}
            or not isinstance(x, (int, float)) or isinstance(x, bool)
            or not isinstance(y, (int, float)) or isinstance(y, bool)):
        raise BrowserSessionError("This page couldn't receive pointer input")
    params: dict[str, object] = {"type": event_type, "x": x, "y": y}
    if event_type == "mouseWheel":
        delta_x, delta_y = event.get("deltaX"), event.get("deltaY")
        if (not isinstance(delta_x, (int, float)) or isinstance(delta_x, bool)
                or not isinstance(delta_y, (int, float)) or isinstance(delta_y, bool)):
            raise BrowserSessionError("This page couldn't receive pointer input")
        params.update(deltaX=delta_x, deltaY=delta_y)
    else:
        button = event.get("button")
        click_count = event.get("clickCount")
        if button is not None:
            if button not in {"none", "left", "middle", "right", "back", "forward"}:
                raise BrowserSessionError("This page couldn't receive pointer input")
            params["button"] = button
        # CDP does not infer the held-button mask from `button`; a pointer press
        # must carry it or a background shared page can ignore the click sequence.
        params["buttons"] = ({"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}.get(button, 0)
                             if event_type != "mouseReleased" and button is not None else 0)
        if click_count is not None:
            if not isinstance(click_count, int) or isinstance(click_count, bool) or click_count < 0:
                raise BrowserSessionError("This page couldn't receive pointer input")
            params["clickCount"] = click_count
    async with CdpClient(endpoint) as cdp:
        await browser_cdp_input.input_call(cdp, "Input.dispatchMouseEvent", **params)


async def dispatch_key_event(endpoint: str, event: dict) -> None:
    """Send a pane key event through CDP so Chrome receives its modifier state."""
    event_type = event.get("eventType")
    key = event.get("key")
    code = event.get("code")
    key_code = event.get("keyCode")
    modifiers = event.get("modifiers", 0)
    if (event_type not in {"keyDown", "keyUp"} or not isinstance(key, str)
            or not isinstance(code, str) or not isinstance(key_code, int) or not isinstance(modifiers, int)):
        raise BrowserSessionError("This page couldn't receive keyboard input")
    text = event.get("text") if event_type == "keyDown" else None
    is_text = isinstance(text, str) and bool(text)
    params: dict[str, object] = {
        # Chrome applies modifier shortcuts only to a keyDown event; rawKeyDown carries
        # the bit but does not consistently update the page's shortcut state.
        "type": "keyDown" if event_type == "keyDown" else event_type,
        "key": key, "code": code,
        "windowsVirtualKeyCode": key_code,
        "modifiers": modifiers,
    }
    if is_text:
        params["text"] = text
    # DevTools does not infer editing commands from synthetic Meta/Ctrl shortcuts.
    # Preserve the DOM key event and ask Chrome to perform the matching native edit.
    if event_type == "keyDown" and key.lower() == "a" and modifiers & 6:
        params["commands"] = ["selectAll"]
    async with CdpClient(endpoint) as cdp:
        await browser_cdp_input.input_call(cdp, "Input.dispatchKeyEvent", **params)


async def page_endpoint(run: RunCommand) -> str:
    """The one resolver of a session's shared page target, for agent commands, probes and the pane: agent-browser runs an empty
    script under a name made up for this lookup, and Chrome says which tab ran it. Nothing a page can set or read takes part."""
    endpoint = await browser_endpoint(run, "This page couldn't be checked")
    tabs = [tab for page in await asyncio.to_thread(page_targets, endpoint) if (tab := str(page.get("webSocketDebuggerUrl"))).startswith("ws")]
    own = await _tabs_that_ran_a_script(run, tabs)
    if len(own) == 1:
        return own[0]
    log.warning("browser page lookup refused: %d of %d tabs ran agent-browser's script", len(own), len(tabs))
    raise BrowserSessionError("This page couldn't be checked")


async def _tabs_that_ran_a_script(run: RunCommand, tabs: Sequence[str]) -> list[str]:
    """The ``tabs`` Chrome reports ran an empty script of agent-browser's. One that hasn't answered in time ran nothing, as far as
    this says."""
    name = f"corsia-{secrets.token_hex(16)}"
    ready = [asyncio.Event() for _ in tabs]
    clients: list[CdpClient] = []
    listening = [asyncio.create_task(ran_script(CdpClient(tab, max_size=None, open_timeout=None), name, each, clients))
                 for tab, each in zip(tabs, ready)]
    try:
        asked = time.monotonic()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*(each.wait() for each in ready)), PAGE_QUESTION_TIMEOUT)
        listened = time.monotonic()
        await run(("eval", f"0 //# sourceURL={name}"), PAGE_QUESTION_TIMEOUT)
        # The script may first have waited its turn behind another command: it counts for no more than its own limit.
        ran = min(time.monotonic() - listened, PAGE_QUESTION_TIMEOUT)
        for cdp in clients:  # Chrome's own process answers this, so a tab that is stuck does too, and after what it reported.
            with contextlib.suppress(websockets.WebSocketException):
                await cdp.send("Target.getTargetInfo")
        # A tab that never began to listen has nothing to say, and must not use up the time of one that has.
        if heard := [task for task, each in zip(listening, ready) if each.is_set()]:
            left = 2 * PAGE_QUESTION_TIMEOUT - (listened - asked) - ran
            await asyncio.wait(heard, timeout=max(min(left, PAGE_QUESTION_TIMEOUT), 0))
        return [tab for tab, task in zip(tabs, listening) if task.done() and task.result()]
    finally:
        for task in listening:
            task.cancel()
        await asyncio.gather(*listening, return_exceptions=True)


async def browser_endpoint(run: RunCommand, refusal: str) -> str:
    """The session's browser-level CDP endpoint, refused with the caller's own wording."""
    endpoint = data_field(await run(("get", "cdp-url"), PAGE_QUESTION_TIMEOUT), "cdpUrl")
    if endpoint is None or not endpoint.startswith("ws"):
        raise BrowserSessionError(refusal)
    return endpoint


async def _visible(cdp: browser_cdp_frames.Session, node: int) -> bool:
    """Whether a node has a box with room in it. One this check found itself must still be in the page, or the check fails.

    Chrome says "no box" both of a hidden node and of one that has left. One known only from an earlier check may have left.
    A node that had left before Chrome handed it back still answers by its nodeId, but Chrome then names a parent 0. That isn't
    always above the node itself (a shadow root's host), so any parent 0 fails the check, an unrelated element's included.
    """
    rect = await border_rect(cdp, strict=node in cdp.found, backendNodeId=node)
    if rect is None and node in cdp.found:
        if 0 in cdp.parents.values():
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
        # Fails for a node that has left, and for one whose frame shows another document (DOM.describeNode answers for that one).
        await cdp.call("DOM.resolveNode", nodeId=protocol_int(cdp.found[node]))
    return rect is not None and rect["width"] > 0 and rect["height"] > 0


def loader_id(tree: dict) -> str:  # The main frame's loader id (its document) in a getFrameTree result, or "".
    loader = ((tree.get("frameTree") or {}).get("frame") or {}).get("loaderId")
    return loader if isinstance(loader, str) else ""


def main_host(tree: dict) -> str:
    return urlparse(browser_own_open.main_url(tree)).hostname or ""


def protocol_int(value: object) -> int:
    if not isinstance(value, int):
        raise BrowserSessionError("This page couldn't be checked")
    return value
