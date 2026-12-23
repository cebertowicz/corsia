"""Whether an agent's `get text` target is, sits in or holds an editable area; on a filled page that read is refused."""
from __future__ import annotations

import asyncio

from websockets.exceptions import WebSocketException

from host_access import browser_cdp_frames
from host_access.browser_cdp import PAGE_PROBE_MAX_MESSAGE, CdpClient, RunCommand
from host_access.browser_cdp_frames import Session
from host_access.browser_dom_hit import is_empty, isolated_context, read_box, remote_object_id
from host_access.browser_session_state import COMMAND_TIMEOUT, BrowserSessionError

EDITABLE_TEXT_REFUSED = (
    "This text wasn't read. A password or saved item was filled in on this page, so until you open another page or "
    "reload this one, get text is refused on an element that is, is inside or holds an area people type in, and on one that couldn't be "
    "checked for that. Read a smaller element that doesn't hold such an area, or take a snapshot to see how the page "
    "is laid out."
)
# As many elements as a shared write's own scan reads in one document (browser_dom_frames); here one document and the
# frames that share its process.
_ELEMENT_LIMIT = 25000
# Chrome can't send a tree nested past about 150 elements, so a page is read this many levels at a time.
_LEVELS = 100
# Whether an element is at the target's place, or "refused" once one there is, is in or holds an editable area.
# Editability is the computed one, so an area that inherits it counts. A page script can't reach a closed shadow root, so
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
      if (element.isContentEditable) editable.push(element);
      if (element.shadowRoot) roots.push(element.shadowRoot);
    }
  }
  if (placed.length && document.designMode === 'on') return 'refused';
  const touches = (element) => editable.some((area) => holds(area, element) || holds(element, area));
  return placed.some(touches) ? 'refused' : placed.length > 0;
}"""


async def refuse_editable_text(run: RunCommand, endpoint: str, selector: str) -> None:
    """Refuse the read unless the target was found and no editable area is, holds or sits in it.

    agent-browser tells a ref's place, not its node, so every element at that place in any of the page's documents is
    checked. Nothing is scrolled, and a target out of view is found too. A page that stops answering is refused once
    COMMAND_TIMEOUT runs out, the limit a saved-login lookup has.
    """
    try:
        async with asyncio.timeout(COMMAND_TIMEOUT), CdpClient(endpoint, max_size=PAGE_PROBE_MAX_MESSAGE) as page:
            box = await read_box(run, selector)
            readable = (box is not None and not is_empty(box) and await _only_plain_text_at(page, box)
                        and await read_box(run, selector) == box)
    except (BrowserSessionError, OSError, TimeoutError, WebSocketException, AttributeError, KeyError, TypeError,
            ValueError) as exc:
        raise BrowserSessionError(EDITABLE_TEXT_REFUSED) from exc
    if not readable:
        raise BrowserSessionError(EDITABLE_TEXT_REFUSED)


async def _only_plain_text_at(page: CdpClient, box: dict) -> bool:
    documents: list[tuple[Session, str, list[int]]] = []

    async def collect(session: Session) -> set[int]:
        trees = [(await session.call("Page.getFrameTree"))["frameTree"]]
        closed = await _closed_roots(session, trees[0]["frame"]["id"])
        while trees:
            tree = trees.pop()
            documents.append((session, tree["frame"]["id"], closed.get(tree["frame"]["id"], [])))
            trees.extend(tree.get("childFrames") or ())
        if len(documents) > browser_cdp_frames.FRAME_LIMIT:
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
        return set()

    async def every_frame(_session: Session, _owner: int) -> bool:
        return True

    await browser_cdp_frames.search_page(page, collect, every_frame)
    found = [await _placed(session, frame_id, closed, box) for session, frame_id, closed in documents]
    return True in found and all(isinstance(at_place, bool) for at_place in found)


async def _closed_roots(session: Session, frame_id: str) -> dict[str, list[int]]:
    """The closed shadow roots in the documents this session reaches, by frame. The browser's own roots are left out."""
    closed: dict[str, list[int]] = {}
    elements = 0
    nodes = [((await session.call("DOM.getDocument", depth=_LEVELS, pierce=True))["root"], frame_id)]
    while nodes:
        node, frame = nodes.pop()
        if node.get("childNodeCount") and "children" not in node:  # the last level of a piece: read on from here
            node = (await session.call("DOM.describeNode", backendNodeId=node["backendNodeId"], depth=_LEVELS, pierce=True))["node"]
        elements += node.get("nodeType") == 1
        if elements > _ELEMENT_LIMIT:
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
        if node.get("shadowRootType") == "closed":
            closed.setdefault(frame, []).append(node["backendNodeId"])
        nodes.extend((child, frame) for child in (*node.get("children", ()), *node.get("shadowRoots", ()))
                     if child.get("shadowRootType") != "user-agent")
        if "contentDocument" in node:
            nodes.append((node["contentDocument"], node["frameId"]))
    return closed


async def _placed(session: Session, frame_id: str, closed: list[int], box: dict) -> object:
    """Whether one document has an element at the box; neither true nor false when that place can't be read."""
    context = await isolated_context(session, frame_id)
    roots = [{"objectId": remote_object_id(await session.call("DOM.resolveNode", backendNodeId=root, executionContextId=context))}
             for root in closed]
    answer = await session.call(
        "Runtime.callFunctionOn", executionContextId=context, functionDeclaration=_AT_PLACE, returnByValue=True, silent=True,
        arguments=[{"value": {key: box[key] for key in ("x", "y", "width", "height")}}, *roots])
    return answer["result"].get("value")
