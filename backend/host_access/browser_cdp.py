"""CDP operations used by the single owned browser-session command path."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Mapping, Sequence, cast
from urllib.parse import urlparse

import websockets

from host_access import browser_cli, browser_cdp_frames, browser_cdp_input, browser_own_open, browser_shown
from host_access.browser_cdp_box import border_rect
from host_access.browser_cdp_targets import WHICH_DOCUMENT, page_targets
from host_access.browser_domain import url_domain
from host_access.browser_session_state import BrowserSessionError, CdpCallError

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

    def __init__(self, endpoint: str, *, max_size: int | None = 2**20, logger: logging.Logger | None = None) -> None:
        self.endpoint = endpoint
        self._max_size = max_size
        # Silent unless a caller passes a logger, so websocket frame contents never reach a log.
        self._logger = logger or SILENT
        self._next_id = 0
        self.session_id: str | None = None
        self.parents: dict[int, int] = {}
        self._session_parents: dict[str, dict[int, int]] = {}
        # Every Target.attachedToTarget seen, with the session it attached under (parentSessionId).
        self.attached: list[dict] = []

    def session_parents(self, session_id: str) -> dict[int, int]:
        return self._session_parents.setdefault(session_id, {})

    def next_request(self) -> int:
        """The id of the next send, for a reader that must know its answer before send returns."""
        return self._next_id + 1

    async def send(self, method: str, *, session_id: str | None = None, **params: object) -> int:
        """Send one command without reading its response; the caller's reader receives it."""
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

    def _event(self, event: dict) -> None:
        params, origin = event.get("params", {}), event.get("sessionId")
        if event.get("method") == "Target.attachedToTarget" and isinstance(params, dict):
            self.attached.append({**params, "parentSessionId": origin})
        elif event.get("method") == "DOM.setChildNodes" and isinstance(params, dict):
            parents = self.parents if origin is None else self.session_parents(str(origin))
            parent = params.get("parentId")
            if isinstance(parent, int):
                for child in params.get("nodes", []):
                    node_id = child.get("nodeId")
                    if isinstance(node_id, int):
                        parents[node_id] = parent

    async def __aenter__(self) -> CdpClient:
        self.socket = await websockets.connect(self.endpoint, max_size=self._max_size, open_timeout=3, close_timeout=1, logger=self._logger)
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.socket.close()


async def page_password_probe(endpoint: str, known: Mapping[str, frozenset[int]]) -> PasswordProbe:
    """Find visible password inputs on the page target, preserving this visit's reveal-toggle nodes (AR3).

    ``known`` maps each guarded visit to its password nodes; only those of the page's own visit apply.

    It covers the top document, in-process (same-origin) frames, open and closed shadow roots, and every
    out-of-process (cross-origin) frame (browser_cdp_frames keys their nodes), and transfers only the matching
    nodes, never the whole DOM. A field in a frame is visible (or shown) only while each frame element above it is.
    """
    async with CdpClient(endpoint, max_size=PAGE_PROBE_MAX_MESSAGE) as cdp:
        frame = await cdp.call("Page.getFrameTree")
        loader, host = loader_id(frame), main_host(frame)
        # A node seen on an earlier visit can still resolve to a box after the page navigates away,
        # which would report a password field the new page does not have.
        known_here = known.get(loader, frozenset())
        current, documents = await browser_cdp_frames.search_page(cdp, _password_inputs, _visible)
        visible = await browser_cdp_frames.shown_keys(documents, current | known_here, _visible)
        shown = await browser_cdp_frames.shown_keys(
            await browser_cdp_frames.shown_documents(documents, visible, test := browser_shown.Shown()), visible, test)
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
    inputs = set()
    for node_id in found.get("nodeIds", []):
        node = (await cdp.call("DOM.describeNode", nodeId=protocol_int(node_id), depth=0)).get("node", {})
        if _is_password_input(node) and not await _display_secret(cdp, node):
            inputs.add(protocol_int(node.get("backendNodeId")))
    return inputs


def _sign_in_action(button: dict) -> bool:
    label = button.get("name", {}).get("value", "")
    disabled = any(prop.get("name") == "disabled" and prop.get("value", {}).get("value") is True
                   for prop in button.get("properties", []))
    return (not disabled and isinstance(label, str)
            and label.strip().casefold() in {"sign in", "log in", "next", "continue", "verify", "submit", "confirm"})


async def _display_secret(cdp: browser_cdp_frames.Session, node: dict) -> bool:
    """Recognize display secrets without reading field values; uncertain context stays guarded."""
    flat = node.get("attributes") or []
    names = {str(name).lower() for name in flat[::2]}
    display_signal = bool(names & {"readonly", "disabled"})
    parent = cdp.parents.get(cast(int, node.get("nodeId")))
    if not isinstance(parent, int):
        return False
    try:
        reveal_levels = 0
        while isinstance(parent, int):
            ancestor = (await cdp.call("DOM.describeNode", nodeId=parent, depth=0)).get("node", {})
            name = str(ancestor.get("nodeName", "")).upper()
            if name == "#DOCUMENT":
                return display_signal
            if reveal_levels < 3 and name not in {"FORM", "BODY"}:
                buttons = (await cdp.call("Accessibility.queryAXTree", nodeId=parent, role="button")).get("nodes", [])
                if any(_sign_in_action(button) for button in buttons):
                    return False
                for button in buttons:
                    label = button.get("name", {}).get("value", "")
                    if isinstance(label, str):
                        label = label.strip().casefold()
                        if label.startswith(("show", "reveal")) and "password" not in label:
                            display_signal = True
                reveal_levels += 1
            if name in {"FORM", "BODY"}:
                reveal_levels = 3
            if reveal_levels == 3 and not display_signal:
                return False
            nearby = await cdp.call(
                "DOM.querySelectorAll", nodeId=parent,
                selector="input:is([type=email i], [autocomplete~=username i], [autocomplete~=email i], [autocomplete~=one-time-code i], [name*=username i], [name*=email i])",
            )
            if nearby.get("nodeIds"):
                return False
            if name == "FORM":
                submit = await cdp.call("DOM.querySelectorAll", nodeId=parent,
                                        selector="button:not([type]), button[type=submit i], input[type=submit i], input[type=image i]")
                if submit.get("nodeIds"):
                    return False
            parent = cdp.parents.get(parent)
    except BrowserSessionError:
        return False
    return False


def _is_password_input(node: dict) -> bool:
    """`input[type=password]` or an input whose autocomplete names a password."""
    if str(node.get("nodeName", "")).upper() != "INPUT":
        return False
    flat = node.get("attributes") or []
    attributes = {str(name).lower(): str(value).strip().lower() for name, value in zip(flat[::2], flat[1::2])}
    return (attributes.get("type") == "password"
            or bool(_PASSWORD_AUTOCOMPLETE & set(attributes.get("autocomplete", "").split())))


async def watch_page_metadata(endpoint: str, report: Callable[[dict], Awaitable[None]]) -> None:
    """Report main-frame URL and title changes from CDP events until the pane closes."""
    async with CdpClient(endpoint) as cdp:
        await cdp.call("Page.enable")
        await _report_page_metadata(cdp, report)
        while True:
            event = json.loads(await cdp.socket.recv())
            method = event.get("method")
            params = event.get("params")
            if not isinstance(params, dict):
                continue
            if method == "Page.frameNavigated":
                frame = params.get("frame")
                if isinstance(frame, dict) and not frame.get("parentId"):
                    await _report_page_metadata(cdp, report, frame.get("url"))
            elif method in {"Page.navigatedWithinDocument", "Page.loadEventFired"}:
                await _report_page_metadata(cdp, report)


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


async def _report_page_metadata(cdp: CdpClient, report: Callable[[dict], Awaitable[None]], url: object = None) -> None:
    """Read page metadata in direct response to a CDP navigation event, never by polling."""
    if not isinstance(url, str):
        tree = await cdp.call("Page.getFrameTree")
        url = tree.get("frameTree", {}).get("frame", {}).get("url")
    if not isinstance(url, str):
        return
    try:
        title_result = await cdp.call("Runtime.evaluate", expression="document.title", returnByValue=True, silent=True)
        title = title_result.get("result", {}).get("value")
    except BrowserSessionError:
        title = None
    await report({"type": "browser_metadata", "url": url, "domain": url_domain(url),
                  "title": title if isinstance(title, str) else None})


async def page_endpoint(run: RunCommand) -> str:
    """The one resolver of a session's shared page target, for agent commands, probes and the pane: every tab, then
    agent-browser, is asked which document it shows, twice at most, and the one tab with its answer is the page."""
    endpoint = await browser_endpoint(run, "This page couldn't be checked")
    asking: list[asyncio.Task[None]] = []
    answers: list[tuple[str, object]] = []
    said: set[object] = set()
    try:
        for _ in range(2):
            tabs = [tab for page in await asyncio.to_thread(page_targets, endpoint)
                    if isinstance(tab := page.get("webSocketDebuggerUrl"), str) and tab.startswith("ws")]
            sent = [asyncio.Event() for _ in tabs]
            asking += [asyncio.create_task(_ask_document(tab, each, answers)) for tab, each in zip(tabs, sent)]
            await asyncio.gather(*(each.wait() for each in sent))
            said.add(_data_field(await run(("eval", WHICH_DOCUMENT), 10), "result"))
            own = {tab for tab, answer in answers if answer in said - {None}}  # A page answers in order: a silent one isn't taken.
            if len(own) == 1:
                return own.pop()
    finally:
        for task in asking:
            task.cancel()
        await asyncio.gather(*asking, return_exceptions=True)
    log.warning("browser page lookup refused: %d of %d tabs matched, %d answers from agent-browser", len(own), len(tabs), len(said - {None}))
    raise BrowserSessionError("This page couldn't be checked")


async def _ask_document(target: str, sent: asyncio.Event, answers: list[tuple[str, object]]) -> None:
    """Add ``target``'s answer to ``answers`` as it arrives, before the connection closes; ``sent`` is set once it is asked."""
    try:
        async with CdpClient(target) as cdp:
            sent.set()  # The call sends before anything waiting on this can run.
            said = await cdp.call("Runtime.evaluate", expression=WHICH_DOCUMENT)  # What a page throws is no answer.
            answers.append((target, None if "exceptionDetails" in said else said.get("result", {}).get("value")))
    except (BrowserSessionError, OSError, websockets.WebSocketException):
        return  # It closed or can't be read.
    finally:
        sent.set()


async def browser_endpoint(run: RunCommand, refusal: str) -> str:
    """The session's browser-level CDP endpoint, refused with the caller's own wording."""
    endpoint = _data_field(await run(("get", "cdp-url"), 10), "cdpUrl")
    if endpoint is None or not endpoint.startswith("ws"):
        raise BrowserSessionError(refusal)
    return endpoint


def _data_field(result: browser_cli.CommandResult, key: str) -> str | None:
    data = browser_cli.json_object(result.stdout).get("data")
    value = data.get(key) if isinstance(data, dict) else None
    return value if not result.returncode and isinstance(value, str) else None


async def _visible(cdp: browser_cdp_frames.Session, node: int) -> bool:
    rect = await border_rect(cdp, backendNodeId=node)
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
