"""Whether an agent's `get text` target is, sits in or holds an editable area; on a filled page that read is refused."""
from __future__ import annotations

from websockets.exceptions import WebSocketException

from host_access import browser_cdp_frames
from host_access.browser_cdp import CdpClient, RunCommand
from host_access.browser_cdp_frames import Session
from host_access.browser_dom_hit import is_empty, isolated_context, read_box
from host_access.browser_session_state import BrowserSessionError

EDITABLE_TEXT_REFUSED = (
    "This text wasn't read. A password or saved item was filled in on this page, so until you open another page or "
    "reload this one, get text is refused on an element that is, is inside or holds an area people type in, and on one that couldn't be "
    "checked for that. Read a smaller element that doesn't hold such an area, or take a snapshot to see how the page "
    "is laid out."
)
# As many elements in one document as a shared write's own scan reads (browser_dom_frames).
_ELEMENT_LIMIT = 25000
# Every element at the target's place, or "refused" once one is, is in or holds an editable area. Editability is the
# computed one, so an area that inherits it counts. `contains` stops at a shadow root, so each climbs to its host.
_AT_PLACE = """function(box, limit) {
  const near = (rect) => ['x', 'y', 'width', 'height'].every((key) => Math.abs(rect[key] - box[key]) <= 1);
  const holds = (outer, node) => {
    for (; node; node = node.getRootNode().host) if (outer.contains(node)) return true;
    return false;
  };
  const roots = [document], placed = [], editable = [];
  let count = 0;
  while (roots.length) {
    const walker = document.createTreeWalker(roots.pop(), NodeFilter.SHOW_ELEMENT);
    let element;
    while ((element = walker.nextNode())) {
      if (++count > limit) return 'refused';
      if (near(element.getBoundingClientRect())) placed.push(element);
      if (element.isContentEditable) editable.push(element);
      if (element.shadowRoot) roots.push(element.shadowRoot);
    }
  }
  if (placed.length && document.designMode === 'on') return 'refused';
  const touches = (element) => editable.some((area) => holds(area, element) || holds(element, area));
  return placed.some(touches) ? 'refused' : placed;
}"""


async def refuse_editable_text(run: RunCommand, endpoint: str, selector: str) -> None:
    """Refuse the read unless the target was found and no editable area is, holds or sits in it.

    agent-browser tells a ref's place, not its node, so every element at that place in any of the page's documents is
    checked. Nothing is scrolled, and a target out of view is found too.
    """
    try:
        async with CdpClient(endpoint) as page:
            box = await read_box(run, selector)
            readable = (box is not None and not is_empty(box) and await _only_plain_text_at(page, box)
                        and await read_box(run, selector) == box)
    except (BrowserSessionError, OSError, TimeoutError, WebSocketException, AttributeError, KeyError, TypeError,
            ValueError) as exc:
        raise BrowserSessionError(EDITABLE_TEXT_REFUSED) from exc
    if not readable:
        raise BrowserSessionError(EDITABLE_TEXT_REFUSED)


async def _only_plain_text_at(page: CdpClient, box: dict) -> bool:
    documents: list[tuple[Session, str]] = []

    async def collect(session: Session) -> set[int]:
        trees = [(await session.call("Page.getFrameTree"))["frameTree"]]
        while trees:
            tree = trees.pop()
            documents.append((session, tree["frame"]["id"]))
            trees.extend(tree.get("childFrames") or ())
        if len(documents) > browser_cdp_frames.FRAME_LIMIT:
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
        return set()

    async def every_frame(_session: Session, _owner: int) -> bool:
        return True

    await browser_cdp_frames.search_page(page, collect, every_frame)
    found = False
    for session, frame_id in documents:
        placed = await _placed(session, frame_id, box)
        if placed is None:
            return False
        for element in placed:
            node = (await session.call("DOM.describeNode", objectId=element))["node"]
            # Page script can't look into a closed shadow root, and the target may be the area inside it.
            if any(root.get("shadowRootType") == "closed" for root in node.get("shadowRoots") or ()):
                return False
            found = True
    return found


async def _placed(session: Session, frame_id: str, box: dict) -> list[str] | None:
    """The elements at the box in one document, by object id; None when one touches an editable area."""
    answer = await session.call(
        "Runtime.callFunctionOn", executionContextId=await isolated_context(session, frame_id),
        functionDeclaration=_AT_PLACE, returnByValue=False, silent=True,
        arguments=[{"value": {key: box[key] for key in ("x", "y", "width", "height")}}, {"value": _ELEMENT_LIMIT}])
    result = answer["result"]
    if "exceptionDetails" in answer or result.get("subtype") != "array":
        return None
    listed = await session.call("Runtime.getProperties", objectId=result["objectId"], ownProperties=True)
    return [entry["value"]["objectId"] for entry in listed["result"] if entry["name"].isdigit()]
