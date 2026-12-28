"""Whether an agent's `get text` target is, sits in or holds an editable area; on a filled page that read is refused."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Sequence

from websockets.exceptions import WebSocketException

from host_access import browser_cdp_frames
from host_access.browser_cdp import CdpClient, RunCommand
from host_access.browser_cdp_frames import Session
from host_access.browser_dom_hit import is_empty, isolated_context, read_box, remote_object_id
from host_access.browser_session_state import BrowserSessionError

log = logging.getLogger(__name__)

EDITABLE_TEXT_REFUSED = (
    "This text wasn't read. A password or saved item was filled in on this page, so until you open another page or "
    "reload this one, get text is refused on an element that is, is inside or holds an area people type in. Read a "
    "smaller element that doesn't hold such an area, or take a snapshot to see how the page is laid out."
)
TEXT_UNCHECKED = (
    "This text wasn't read. A password or saved item was filled in on this page, so until you open another page or "
    "reload this one, get text first checks for areas people type in, and that check couldn't be made. Take a new "
    "snapshot: it shows how the page is laid out, and gives new refs if this element moved or went away."
)
# What one document answers about the target's place.
_EDITABLE, _PLAIN, _NOTHING = "editable", "plain", "nothing"
# Chrome can't send a tree nested past about 150 elements, so a page is read this many levels at a time.
_LEVELS = 100
# What is at the target's place: "editable" once an element there is, is in or holds an editable area. Editability is the
# computed one, so an area that inherits it counts. It is false for a textarea, whose own text is its default value, so a
# textarea counts by having text; an empty one has none to read. A page script can't reach a closed shadow root, so
# those are passed in. `contains` stops at a shadow root, so each climbs to its host.
_AT_PLACE = """function(box, ...closed) {
  const near = (rect) => ['x', 'y', 'width', 'height'].every((key) => Math.abs(rect[key] - box[key]) <= 1);
  const holds = (outer, node) => {
    for (; node; node = node.getRootNode().host) if (outer.contains(node)) return true;
    return false;
  };
  const roots = [document, ...closed], placed = [], editable = [];
  while (roots.length) {
    const walker = document.createTreeWalker(roots.pop(), NodeFilter.SHOW_ELEMENT);
    let element;
    while ((element = walker.nextNode())) {
      if (near(element.getBoundingClientRect())) placed.push(element);
      if (element.isContentEditable || (element.localName === 'textarea' && element.textContent !== '')) editable.push(element);
      if (element.shadowRoot) roots.push(element.shadowRoot);
    }
  }
  if (placed.length && document.designMode === 'on') return 'editable';
  const touches = (element) => editable.some((area) => holds(area, element) || holds(element, area));
  return placed.some(touches) ? 'editable' : placed.length ? 'plain' : 'nothing';
}"""


async def time_for_read(thread_id: str, run: RunCommand, endpoint: str, args: Sequence[str], timeout: float) -> float:
    """Refuse a `get text` unless its target was found and no editable area is, holds or sits in it.

    Returns what is left of the command's time limit, which covers this check and the read together; any other command
    keeps all of it. agent-browser tells a ref's place, not its node, so every element at that place in any of the page's
    documents is checked. Nothing is scrolled, and a target out of view is found too.
    """
    if tuple(args[:2]) != ("get", "text") or len(args) < 3:
        return timeout
    started = time.monotonic()
    try:
        # The whole page's tree is read, and an element can carry an image in an attribute, so messages have no cap.
        async with asyncio.timeout(timeout), CdpClient(endpoint, max_size=None) as page:
            box = await read_box(run, args[2])
            at_place = None if box is None or is_empty(box) else await _at_place(page, box)
            checked = at_place == _PLAIN and await read_box(run, args[2]) == box
    except (BrowserSessionError, OSError, TimeoutError, WebSocketException, AttributeError, KeyError, TypeError,
            ValueError) as exc:  # the type only: an error's text can quote the page
        log.warning("browser get text check failed for thread %s: %s", thread_id, type(exc).__name__)
        raise BrowserSessionError(TEXT_UNCHECKED) from exc
    if at_place == _EDITABLE:
        raise BrowserSessionError(EDITABLE_TEXT_REFUSED)
    if not checked:
        raise BrowserSessionError(TEXT_UNCHECKED)
    return max(0.0, timeout - (time.monotonic() - started))


async def _at_place(page: CdpClient, box: dict) -> str | None:
    """What is at the target's place in the page's documents: an editable area, only plain elements, or nothing."""
    documents: list[tuple[Session, str, list[int]]] = []

    async def collect(session: Session) -> set[int]:
        trees = [(await session.call("Page.getFrameTree"))["frameTree"]]
        closed = await _closed_roots(session, trees[0]["frame"]["id"])
        while trees:
            tree = trees.pop()
            documents.append((session, tree["frame"]["id"], closed.get(tree["frame"]["id"], [])))
            trees.extend(tree.get("childFrames") or ())
        return set()

    async def every_frame(_session: Session, _owner: int) -> bool:
        return True

    _, read = await browser_cdp_frames.search_page(page, collect, every_frame)
    found = {await _placed(session, frame_id, closed, box) for session, frame_id, closed in documents}
    browser_cdp_frames.require_every_frame(page, {session.session_id for session, _shown in read.values()})
    if not found <= {_EDITABLE, _PLAIN, _NOTHING}:  # the page's script failed in a document
        raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
    return next((answer for answer in (_EDITABLE, _PLAIN) if answer in found), None)


async def _closed_roots(session: Session, frame_id: str) -> dict[str, list[int]]:
    """The closed shadow roots in the documents this session reaches, by frame. The browser's own roots are left out."""
    closed: dict[str, list[int]] = {}
    nodes = [((await session.call("DOM.getDocument", depth=_LEVELS, pierce=True))["root"], frame_id)]
    while nodes:
        node, frame = nodes.pop()
        if node.get("childNodeCount") and "children" not in node:  # the last level of a piece: read on from here
            node = (await session.call("DOM.describeNode", backendNodeId=node["backendNodeId"], depth=_LEVELS, pierce=True))["node"]
        if node.get("shadowRootType") == "closed":
            closed.setdefault(frame, []).append(node["backendNodeId"])
        nodes.extend((child, frame) for child in (*node.get("children", ()), *node.get("shadowRoots", ()))
                     if child.get("shadowRootType") != "user-agent")
        if "contentDocument" in node:
            nodes.append((node["contentDocument"], node["frameId"]))
    return closed


async def _placed(session: Session, frame_id: str, closed: list[int], box: dict) -> object:
    """What one document has at the box; None when its script failed."""
    context = await isolated_context(session, frame_id)
    roots = [{"objectId": remote_object_id(await session.call("DOM.resolveNode", backendNodeId=root, executionContextId=context))}
             for root in closed]
    answer = await session.call(
        "Runtime.callFunctionOn", executionContextId=context, functionDeclaration=_AT_PLACE, returnByValue=True, silent=True,
        arguments=[{"value": {key: box[key] for key in ("x", "y", "width", "height")}}, *roots])
    return answer["result"].get("value")
