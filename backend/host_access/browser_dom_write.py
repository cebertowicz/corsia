"""Agent targets located in the shared page and page-context DOM writes while a person has the pane open (AR1)."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Callable, Sequence

from host_access import browser_cdp_frames, browser_dom_hit
from host_access.browser_cdp import CdpClient, RunCommand, protocol_int
from host_access.browser_cdp_box import Rect, border_rect
from host_access.browser_cdp_frames import Session
from host_access.browser_dom_frames import FrameWalk, locate_in_frames, moved, shifted, walk_frames
from host_access.browser_dom_hit import (
    Located, box_matches as _box_matches, cover_tag as _cover, in_viewport as _in_viewport,
    is_empty as _is_empty, isolated_context as _isolated_context, node_at_centre as _node_at_centre,
    node_for_box as _node_for_box,
    remote_object_id as _object_id, page_viewport as _viewport, read_box as _box,
)
from host_access.browser_session_state import BrowserSessionError, PageCrashed, nothing_sent
from infra.product_events import emit_product_event

# Where an agent wrote: the field's border box and its first label's, in page CSS pixels.
FieldTarget = Callable[[Rect, Rect | None], None]
# Agent commands that run as page-context DOM writes while a person has the pane open (AR1).
DOM_WRITES = frozenset({"click", "fill", "type", "select"})
_WRITE_REFUSALS = {
    "no_box": "the element has no box on the page",
    "stale_ref": ("the element has no box on the page; the page may have changed since your snapshot, "
                  "so take a new snapshot and use its refs"),
    "covered": "another element covers it",
    "ambiguous": "an element at the same place in more than one frame on the page matches it",
    "moving": "the page kept moving",
    "off_screen": "it never came into view",
    "page_error": "the page refused the change",
    "rich_text": "it is a rich-text editor, which this path can't fill",
    "not_field": "it isn't a text field or a dropdown",
    "rejected_value": "the field didn't keep the value",
    "no_option": "the dropdown has no option with that value or label",
}
# A write the page applied and then changed itself, as a currency field turns 325 into $325.00. It is not reported as
# success, and the reply never carries what the field holds (R4): the agent reads that from its next snapshot.
PAGE_CHANGED_VALUE = ("Written, but the page then changed the field, so it no longer holds exactly what you sent (pages "
                      "often reformat an amount or a date). Take a snapshot to read what it holds now, and check it "
                      "is right before you go on.")
_SETTLE_INTERVAL = browser_dom_hit.SETTLE_INTERVAL
_SETTLE_READS = browser_dom_hit.SETTLE_READS
_ON_A_LINE = "on_a_line"  # how a node was found, never a refusal


class DomWriteRefused(BrowserSessionError):
    """A page-context write that could not be proven, refused instead of sent as the person's input."""

    def __init__(self, reason: str, cover: str | None = None) -> None:
        why = _WRITE_REFUSALS[reason] + (f" (a <{cover}>)" if cover else "")
        super().__init__(
            "The person has this browser open, so clicks and typing run inside the page without moving "
            f"their cursor, and this one couldn't: {why}. Nothing was sent as real "
            "input. Try another element, or ask the person in chat to do this step.")
        self.reason = reason


def is_dom_write(args: Sequence[str]) -> bool:
    """Whether an agent command is one the shared page runs as a page-context DOM write."""
    return len(args) >= 2 and args[0] in DOM_WRITES


async def shared_action(run: RunCommand, endpoint: str, args: Sequence[str],
                        on_field: FieldTarget | None = None) -> str:
    """Perform a click, fill, type or select inside the page without moving the shared focus or pointer.

    It returns "ok" only when the page function reports the write applied, PAGE_CHANGED_VALUE when the page's
    own handler then replaced it with another value, and otherwise raises DomWriteRefused; it never falls back
    to agent-browser's native input, which moves the person's focus, caret and pointer. After a fill or type, ``on_field`` receives the written field's place.
    """
    async with CdpClient(endpoint) as page:
        with nothing_sent():
            try:
                await browser_cdp_frames.hear_crash(page)
                found, unresolved, cover = await _locate(run, page, args[1], by_line=args[0] == "click")
            except BrowserSessionError as exc:
                raise DomWriteRefused("page_error") from exc
            if found is None:
                raise DomWriteRefused(unresolved, cover)
        return await write_to(found, args, on_field)


async def write_to(found: Located, args: Sequence[str], on_field: FieldTarget | None = None) -> str:
    """Run the page-context write on a target already located; shared_action says what it returns."""
    cdp, writing = found.cdp, False
    try:
        context_id = await _isolated_context(cdp, found.frame_id)
        resolved = await cdp.call("DOM.resolveNode", backendNodeId=found.node, executionContextId=context_id)
        object_id, writing = _object_id(resolved), True
        outcome = await cdp.call("Runtime.callFunctionOn", objectId=object_id, functionDeclaration=_WRITE,
                                 arguments=_write_arguments(args), awaitPromise=True, returnByValue=True,
                                 silent=True)
    except BrowserSessionError as exc:
        if writing and isinstance(exc, PageCrashed):
            raise BrowserSessionError(browser_cdp_frames.CRASHED_MEANWHILE) from exc
        raise DomWriteRefused("page_error") from exc
    # A page function that throws is reported here, not as a protocol error.
    if "exceptionDetails" in outcome:
        raise DomWriteRefused("page_error")
    status = outcome.get("result", {}).get("value")
    if status not in {"ok", "page_changed"}:
        raise DomWriteRefused(status if status in _WRITE_REFUSALS else "page_error")
    if on_field is not None and args[0] in {"fill", "type"}:
        await _report_field(cdp, found.node, object_id, on_field, found.shift)
    return "ok" if status == "ok" else PAGE_CHANGED_VALUE


async def counted_shared_action(run: RunCommand, endpoint: str, args: Sequence[str], thread_id: str,
                                on_field: FieldTarget | None = None) -> str:
    """shared_action, with a refusal and a value the page then changed each emitted as a browser_pane product event.

    A changed value is not a refusal: the write applied, and then the page's own handler replaced it.
    """
    try:
        written = await shared_action(run, endpoint, args, on_field)
    except DomWriteRefused as exc:
        await asyncio.to_thread(emit_product_event, "browser_pane", "agent_write_refused", thread_id=thread_id,
                                properties={"command": args[0], "reason": exc.reason})
        raise
    if written == PAGE_CHANGED_VALUE:
        await asyncio.to_thread(emit_product_event, "browser_pane", "agent_write_page_changed", thread_id=thread_id,
                                properties={"command": args[0]})
    return written


async def target_node(run: RunCommand, endpoint: str, selector: str) -> int | None:
    """The backendNodeId an agent ref or CSS selector names, located as the write path locates it.

    A read never scrolls the person's page, so a target outside the viewport is not located (None). It
    reads the main page only: a node inside a frame is not located here, which the password guard treats
    as a target it cannot clear.
    """
    async with CdpClient(endpoint) as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        return (await _locate_in_page(run, cdp, selector, scroll=False))[0]


async def locate_target(run: RunCommand, page: CdpClient, selector: str, *, by_line: bool = False,
                        limited: bool = True, walk: FrameWalk | None = None) -> Located | None:
    """The node an agent ref or CSS selector names, in the page or a frame, located exactly as a write
    locates it (scrolling it into view as the native fill does); None when it can't be located."""
    return (await _locate(run, page, selector, by_line=by_line, limited=limited, walked=walk))[0]


async def is_dropdown(run: RunCommand, endpoint: str, selector: str) -> bool:
    """Whether an agent's ref or CSS selector names a native <select>.

    What the target holds tells, wherever it is on the page. Without options there is no choice to lose, and the hit
    test only tells an empty dropdown from a field: one it can't hit-test is not reported as a dropdown.
    """
    if await browser_dom_hit.holds_options(run, selector):
        return True
    box = await _box(run, selector)
    if box is None or _is_empty(box):
        return False
    async with CdpClient(endpoint) as cdp:
        try:
            await browser_cdp_frames.hear_crash(cdp)
            if not _in_viewport(await _viewport(cdp), box):
                # With no pane open nobody sees the scroll, and the native fill scrolls its target the same way.
                await run(("scrollintoview", selector), 10)
                box = await _box(run, selector)
                if box is None or _is_empty(box):
                    return False
            node = await _node_at_centre(cdp, box)
            if not node or not await _box_matches(cdp, node, box):
                return False
            name = (await cdp.call("DOM.describeNode", backendNodeId=node)).get("node", {}).get("nodeName")
        except BrowserSessionError:
            return False
    return name == "SELECT"


async def _locate(run: RunCommand, page: CdpClient, selector: str, *, by_line: bool = False, limited: bool = True,
                  walked: FrameWalk | None = None) -> tuple[Located | None, str, str | None]:
    """Find the node a write acts on, why not if absent, and the tag of what covers it.

    ``by_line`` (a click) also finds a wrapped link by one of its lines when the middle of its outline is blank.
    That match is known only by its outline, so the frames are searched for a look-alike before it is used.

    The main page is tried first. Only when it fails is the target looked for in a frame, because
    agent-browser measures an element inside a frame from that frame's own corner. Frames are searched
    before the page is scrolled to clear a cover, since a target in a frame always misses the page's hit
    test and would otherwise scroll the person's page on every write into a frame. That scroll moves the
    frames too, so their places are read again after it.

    ``walked`` is a walk already made on this connection. Chrome names each cross-site frame once per connection, so
    it is reused, with the frames' places read again. ``limited=False`` searches any number of frames and elements.
    """
    node, reason, box = await _locate_in_page(run, page, selector, by_line=by_line)
    walk = None
    deferred = reason == _ON_A_LINE
    for retry in (False, True):
        if node is not None and not deferred:
            return Located(node, page), reason, None
        if walk is None:
            walk = await moved(walked) if walked is not None else await walk_frames(page, limited=limited)
        found, framed, framed_cover = await locate_in_frames(
            run, page, selector, box, walk, defer_when_missed=not retry and reason == "covered", by_line=by_line,
            limited=limited)
        if framed == "ambiguous":
            return None, framed, None
        if node is not None:
            return Located(node, page, on_a_line=reason == _ON_A_LINE), reason, None
        if found is not None:
            return found, "covered", None
        deferred = framed == "retry"
        if reason != "covered":
            return None, reason, None
        if retry:
            break
        # A sticky header or a bottom bar covers part of the viewport, so a target in view can sit under
        # it. scrollintoview centres the target, as a person scrolls a link clear of a banner to click it.
        await run(("scrollintoview", selector), 10)
        deferred = True
        # The page's own box settles first; then the frame owners are read until they hold still too, since a
        # target measured from its frame's corner doesn't move while the frame does.
        node, reason, box = await _settled_hit(run, page, selector, await _box(run, selector), by_line=by_line)
        walk = await moved(walk)
    if framed:
        return None, reason, framed_cover
    return None, reason, await _cover(page, await _box(run, selector))


async def _locate_in_page(run: RunCommand, cdp: CdpClient, selector: str, *,
                          scroll: bool = True, by_line: bool = False) -> tuple[int | None, str, dict | None]:
    """Find the node at the centre of agent-browser's box for a ref or selector, why not if absent, and the last box read."""
    box = await _box(run, selector)
    if box is not None and not _is_empty(box) and not _in_viewport(await _viewport(cdp), box):
        if not scroll:
            return None, "no_box", box
        # The hit test reads only the viewport. Scrolling moves neither focus nor pointer, and
        # agent-browser's own click scrolls its target into view the same way.
        await run(("scrollintoview", selector), 10)
        box = await _box(run, selector)
    return await _settled_hit(run, cdp, selector, box, by_line=by_line)


async def _settled_hit(run: RunCommand, cdp: CdpClient, selector: str, box: dict | None, *,
                       by_line: bool = False) -> tuple[int | None, str, dict | None]:
    # The box comes from agent-browser and the hit test from CDP, so the page can move between the two
    # reads. A hit test holds only when the box was in view and the same before and after it.
    seen = False
    for _ in range(_SETTLE_READS):
        if box is None or _is_empty(box):
            # agent-browser reports an all-zero box, not an error, for a hidden element and for a ref
            # whose node the page replaced since the snapshot; for a ref the second is far likelier.
            return None, "stale_ref" if box is not None and _is_ref(selector) else "no_box", box
        in_view = _in_viewport(await _viewport(cdp), box)
        seen = seen or in_view
        node = await _hit(cdp, selector, box) if in_view else None
        on_a_line = await browser_dom_hit.node_on_a_line(cdp, box) if by_line and in_view and node is None else None
        after = await _box(run, selector)
        if in_view and after == box:
            return (on_a_line, _ON_A_LINE, box) if on_a_line else (node, "covered", box)
        box = after
        await asyncio.sleep(_SETTLE_INTERVAL)
    # The target never held still in view, so no hit test on it can be trusted.
    return None, "moving" if seen else "off_screen", box


async def _hit(cdp: CdpClient, selector: str, box: dict) -> int | None:
    """The target node at the box's centre, or None when something else is there."""
    if not _is_ref(selector):
        found, node = await _css_target(cdp, selector, box)
        if found:
            return node
    return await _node_for_box(cdp, box)


async def _css_target(cdp: CdpClient, selector: str, box: dict) -> tuple[bool, int | None]:
    """Resolve the actual CSS target; a hit on it or its descendants is unobstructed."""
    context = await _isolated_context(cdp)
    result = await cdp.call("Runtime.evaluate", contextId=context, returnByValue=False, silent=True,
                            expression=f"document.querySelector({json.dumps(selector)})")
    target = result.get("result", {}).get("objectId")
    if "exceptionDetails" in result or not isinstance(target, str):
        # Native selectors in frames or its extended selector syntax (which querySelector throws on,
        # returning the error object's id) keep the existing resolver.
        return False, None
    description = await cdp.call("DOM.describeNode", objectId=target)
    node = protocol_int(description.get("node", {}).get("backendNodeId"))
    if not await _box_matches(cdp, node, box):
        # A same-named target in another selected frame is not this node.
        return False, None
    hit = await cdp.call(
        "Runtime.callFunctionOn", objectId=target, returnByValue=True, silent=True,
        functionDeclaration="""function(x, y) {
          const root = this.getRootNode();
          let hit = root.elementFromPoint(x, y);
          while (hit) {
            if (hit === this || this.contains(hit)) return true;
            const tree = hit.getRootNode();
            hit = tree instanceof ShadowRoot ? tree.host : null;
          }
          return false;
        }""", arguments=[{"value": box["x"] + box["width"] / 2},
                         {"value": box["y"] + box["height"] / 2}],
    )
    if hit.get("result", {}).get("value") is not True:
        return True, None
    return True, node


def _is_ref(selector: str) -> bool:
    return re.fullmatch(r"(?:@|ref=)?e\d+", selector) is not None


async def _report_field(cdp: Session, node: int, object_id: str, on_field: FieldTarget,
                        shift: tuple[float, float] = (0, 0)) -> None:
    field = await border_rect(cdp, backendNodeId=node)
    if field is None or field["width"] <= 0 or field["height"] <= 0:
        # The write removed or hid its own field, so there is no field left to mark.
        return
    try:
        label = await cdp.call("Runtime.callFunctionOn", objectId=object_id, returnByValue=False, silent=True,
                               functionDeclaration="function() { return (this.labels && this.labels[0]) || null; }")
    except BrowserSessionError:
        return  # The write is in, so a page that can't be asked any more costs only the mark, as for the box above.
    label_id = label.get("result", {}).get("objectId")
    label_box = await border_rect(cdp, objectId=label_id) if isinstance(label_id, str) else None
    # A cross-site frame's own target measures from the frame's corner, so its rects move to the page's.
    on_field(shifted(field, shift), shifted(label_box, shift) if label_box is not None else None)


# The fixed page-context write (Governance R4): it takes only a command, values and an append flag,
# returns only "ok", "page_changed" or the reason it could not write, and never returns a field's value.
_WRITE = """function(command, values, append) {
  if (command === 'click') {
    // The press and release a person's click makes come first: custom dropdowns and menus open on pointerdown or
    // mousedown and never see a bare click. They go to the element itself, at its centre, with the left button.
    // As in Chrome, a page that cancels pointerdown gets no mousedown or mouseup from that press, but still a click.
    const box = this.getBoundingClientRect();
    const at = {bubbles: true, cancelable: true, composed: true, button: 0, view: window,
                clientX: box.left + box.width / 2, clientY: box.top + box.height / 2};
    const pointer = {...at, pointerId: 1, pointerType: 'mouse', isPrimary: true};
    const mouse = this.dispatchEvent(new PointerEvent('pointerdown', {...pointer, buttons: 1}));
    if (mouse) this.dispatchEvent(new MouseEvent('mousedown', {...at, buttons: 1}));
    this.dispatchEvent(new PointerEvent('pointerup', {...pointer, buttons: 0}));
    if (mouse) this.dispatchEvent(new MouseEvent('mouseup', {...at, buttons: 0}));
    // SVG and other non-HTML elements have no click(); a bubbling click event reaches the same handlers.
    if (typeof this.click === 'function') this.click();
    else this.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, composed: true}));
    return 'ok';
  }
  const changed = () => {
    this.dispatchEvent(new Event('input', {bubbles: true}));
    this.dispatchEvent(new Event('change', {bubbles: true}));
  };
  if (this instanceof HTMLSelectElement) {
    const options = Array.from(this.options);
    const chosen = values.map(value => options.find(option => option.value === value)
      || options.find(option => option.label === value));
    if (!chosen.length || chosen.some(option => !option)) return 'no_option';
    if (this.multiple) options.forEach(option => { option.selected = chosen.includes(option); });
    else Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(this, chosen[0].value);
    changed();
    return 'ok';
  }
  if (command === 'select') return 'not_field';
  const proto = this instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
    : this instanceof HTMLInputElement ? HTMLInputElement.prototype : null;
  if (proto === null) return this.isContentEditable ? 'rich_text' : 'not_field';
  const value = append ? this.value + values[0] : values[0];
  // A component that holds its own value (a number field parsing what was typed) reports it in its own change event.
  // The component is the field's shadow host, or its nearest custom-element ancestor when a shadow polyfill keeps the
  // field in the component's light DOM. Only an empty report after a non-empty write is used; nothing else is read.
  // The prototype getters are read because a form's named fields shadow its own properties (an input named parentNode).
  const parentOf = Object.getOwnPropertyDescriptor(Node.prototype, 'parentNode').get;
  const nameOf = Object.getOwnPropertyDescriptor(Element.prototype, 'localName').get;
  let host = null;
  for (let node = parentOf.call(this); node && node !== document; node = parentOf.call(node)) {
    if (node instanceof ShadowRoot) { host = node.host; break; }
    if (node instanceof Element && nameOf.call(node).includes('-')) { host = node; break; }
  }
  let reportedEmpty = false;
  const heard = event => {
    const detail = event.detail;
    if (detail && typeof detail === 'object' && 'value' in detail) reportedEmpty = detail.value === '';
  };
  if (host) host.addEventListener('change', heard);
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(this, value);
  try { changed(); } finally { if (host) host.removeEventListener('change', heard); }
  if (value !== '' && reportedEmpty) return 'rejected_value';
  if (this.value === value) return 'ok';
  // The page's own input or change handler replaced what was sent (a currency or date field reformatting it).
  // An emptied field didn't keep the value; another value is reported apart from success, never returned.
  return this.value === '' ? 'rejected_value' : 'page_changed';
}"""


def _write_arguments(args: Sequence[str]) -> list[dict]:
    values = list(args[2:]) if args[0] == "select" else [args[2] if len(args) > 2 else ""]
    return [{"value": args[0]}, {"value": values}, {"value": args[0] == "type"}]
