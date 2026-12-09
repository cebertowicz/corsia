"""Locate editable boxes without reading the page's values or text."""
from __future__ import annotations

import math

from host_access import browser_cdp_frames, browser_dom_hit
from host_access.browser_cdp import Rect
from host_access.browser_cdp_batch import BatchingCdpClient
from host_access.browser_session_state import BrowserSessionError

# Selectors classify without fetching any attributes, including value. Earlier kinds win.
_INPUT = 'input:not(:disabled):not([readonly])'
_SELECTORS = (
    ('password', f'{_INPUT}[type=password i]'),
    ('one-time-code', f'{_INPUT}[autocomplete~=one-time-code i]'),
    ('email', f'{_INPUT}[inputmode=email i], {_INPUT}[type=email i]'),
    ('tel', f'{_INPUT}[inputmode=tel i], {_INPUT}[type=tel i]'),
    ('url', f'{_INPUT}[inputmode=url i], {_INPUT}[type=url i]'),
    ('search', f'{_INPUT}[inputmode=search i], {_INPUT}[type=search i]'),
    ('number', f'{_INPUT}[inputmode=numeric i], {_INPUT}[inputmode=decimal i], {_INPUT}[type=number i]'),
    ('text', f'{_INPUT}:not([type]), ' + ', '.join(f'{_INPUT}[type={kind} i]' for kind in ('text', 'password', 'email', 'tel', 'url', 'search', 'number'))),
    ('textarea', 'textarea:not(:disabled):not([readonly])'),
    ('editable', '[contenteditable]:not([contenteditable=false i])'),
)

# One read asks Chrome for the box of every matched node in every document, then hit-tests those in view,
# each as one batch, and a touch pane re-runs it after every frame pause. DOM.getBoxModel is the only
# value-free source of a node's position, so nothing cheaper finds the fields in view first; what is
# bounded is how many nodes one read examines. The read runs once per frame pause, whose quiet window is
# 250 ms, so a read must cost a fraction of that: about 50 ms. Measured on Chrome for Testing 152
# (--headless=new, own /tmp profile, 756x412 viewport, median of 5 reads each, 2026-11-23), on pages with
# the in-view fields last in document order: about 9 ms fixed plus 0.025 ms per matched node off screen
# (33 ms at 1,000, 47 ms at 1,500); 0.045 ms per node when every node is in view (24 ms at 400, 61 ms at
# 1,200); a 2,000-paragraph editor in view adds about 10 ms. 1,000 nodes keeps each of those near 50 ms.
# A page with more matched nodes than this gets boxes for the first 1,000, in kind order (password first)
# and then document order.
_PROBED_NODE_LIMIT = 1000
# The room the pane leaves between a raised field and the phone keyboard's top edge (FIELD_GAP in browserPaneGeometry.ts).
# A phone pane asks the page for its own size, so a page pixel is a pane pixel.
_FIELD_GAP = 8
# Fields that hold more than one line: only these report where the caret's line is.
_MULTI_LINE = frozenset({'textarea', 'editable'})
# Run on the focused multi-line field in a world of ours. Returns the top and bottom of the line the caret is on, in its
# document's viewport pixels, and nothing else: no text is read, and not where along the line the caret is. A textarea's
# caret line is the first line, going down its inline-end edge, that ends at or after the caret (a hit test there gives the
# line's end offset); an editable's comes from its selection. Null when the caret is not in view.
_CARET_LINE = r"""function () {
  const el = this, doc = el.ownerDocument, view = doc.defaultView, style = view.getComputedStyle(el), box = el.getBoundingClientRect();
  const px = (value) => Number.parseFloat(value) || 0;
  if (el.localName !== 'textarea') {
    const selection = view.getSelection();
    const node = selection && selection.focusNode;
    if (!node || !el.contains(node)) return null;
    const range = doc.createRange();
    range.setStart(node, selection.focusOffset);
    const rect = range.getClientRects()[0] || (node.nodeType === 1 ? node : node.parentElement).getBoundingClientRect();
    return [rect.top, rect.bottom];
  }
  const caret = el.selectionDirection === 'backward' ? el.selectionStart : el.selectionEnd;
  const left = box.left + el.clientLeft;
  const x = style.direction === 'rtl' ? left + px(style.paddingLeft) + 1 : left + el.clientWidth - px(style.paddingRight) - 1;
  const top = Math.max(Math.ceil(box.top + el.clientTop + px(style.paddingTop)), 0);
  const bottom = Math.min(Math.floor(box.top + el.clientTop + el.clientHeight - px(style.paddingBottom)), view.innerHeight) - 1;
  const ends = (y) => { const found = doc.caretPositionFromPoint(x, y); return found && found.offsetNode === el ? found.offset : -1; };
  let low = top, high = bottom + 1;
  while (low < high) { const mid = (low + high) >> 1; if (ends(mid) >= caret) high = mid; else low = mid + 1; }
  if (low > bottom) return null;
  return [low, low + (px(style.lineHeight) || px(style.fontSize) * 1.2)];
}"""


async def probe_fields(endpoint: str, width: float, height: float, reveal: bool = False) -> tuple[list[dict], tuple[object, object] | None]:
    """Return geometry and an internal focus identity, without fetching attributes or values.

    With `reveal` (the person has just tapped the page), a focused field cut by the view, or ending closer to its bottom
    edge than the pane's keyboard gap, is scrolled into view with that gap below it, and the read runs again so every box
    is reported where the scroll left it. Without it nothing on the page moves, whatever holds the focus.
    """
    fields, focused, scrolled = await _read(endpoint, width, height, reveal)
    if scrolled:
        fields, focused, _scrolled = await _read(endpoint, width, height, False)
    return fields, focused


async def _read(endpoint: str, width: float, height: float, reveal: bool) -> tuple[list[dict], tuple[object, object] | None, bool]:
    async with BatchingCdpClient(endpoint) as client:
        cdp: browser_cdp_frames.Session = client
        fields: list[dict] = []
        focused: tuple[object, object] | None = None
        pending: list[tuple[browser_cdp_frames.Session, float, float, tuple[float, float, float, float]]] = [(cdp, 0, 0, (0, 0, width, height))]
        visited = 0
        budget = _PROBED_NODE_LIMIT
        scrolled = False
        while pending and budget > 0:
            session, x, y, clip = pending.pop()
            found, active, budget, moved = await _document_fields(client, session, x, y, clip, budget, reveal)
            fields.extend(found)
            focused = active or focused
            scrolled = scrolled or moved
            for child, owner, _loader in await browser_cdp_frames.child_frames(cdp, session):
                try:
                    model = await session.call('DOM.getBoxModel', backendNodeId=owner)
                except BrowserSessionError:
                    continue
                quad = model.get('model', {}).get('content', [])
                if len(quad) >= 8:
                    frame_x, frame_y = quad[0], quad[1]
                    left, top = max(0, clip[0] - frame_x), max(0, clip[1] - frame_y)
                    right, bottom = min(quad[2] - frame_x, clip[2] - frame_x), min(quad[5] - frame_y, clip[3] - frame_y)
                    if right > left and bottom > top:
                        pending.append((child, x + frame_x, y + frame_y, (left, top, right, bottom)))
            visited += 1
            if visited > browser_cdp_frames.FRAME_LIMIT:
                break
        return fields, focused, scrolled


async def _search(cdp: browser_cdp_frames.Session, query: str) -> list[int]:
    search = await cdp.call('DOM.performSearch', query=query, includeUserAgentShadowDOM=False)
    search_id = search.get('searchId')
    count = search.get('resultCount', 0)
    try:
        result = await cdp.call('DOM.getSearchResults', searchId=search_id, fromIndex=0, toIndex=count) if count else {}
    finally:
        await cdp.call('DOM.discardSearchResults', searchId=search_id)
    return [node for node in result.get('nodeIds', []) if isinstance(node, int)]


def _inside(parents: dict[int, int], hit: object, node: int) -> bool:
    """True when `hit` sits inside `node`, walking the parent ids Chrome pushed with the hit; no CDP call."""
    steps = 0
    while isinstance(hit, int) and steps <= len(parents):
        if hit == node:
            return True
        hit = parents.get(hit)
        steps += 1
    return False


def _scroll_and_clip(metrics: dict, clip: tuple[float, float, float, float]) -> tuple[float, float, tuple[float, float, float, float]]:
    """A document's scroll offset from its layout metrics, and `clip` cut to the viewport those metrics report.

    Without these numbers no point can be placed, so the read fails rather than guess an unscrolled page.
    """
    viewport = metrics.get('cssVisualViewport')
    values: list[float] = []
    for key in ('pageX', 'pageY', 'clientWidth', 'clientHeight'):
        value = viewport.get(key) if isinstance(viewport, dict) else None
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise BrowserSessionError("This page couldn't be checked")
        values.append(float(value))
    page_x, page_y, width, height = values
    return page_x, page_y, (clip[0], clip[1], min(clip[2], width), min(clip[3], height))


def _border(model: dict | None) -> Rect | None:
    """A batched DOM.getBoxModel reply as border_rect reads one; None when the node renders no box."""
    border = (model or {}).get('model', {}).get('border')
    if not isinstance(border, list) or len(border) < 8:
        return None
    x, y = border[0], border[1]
    return {'x': x, 'y': y, 'width': border[2] - x, 'height': border[5] - y}


async def _document_fields(client: BatchingCdpClient, cdp: browser_cdp_frames.Session, offset_x: float, offset_y: float,
                           clip: tuple[float, float, float, float],
                           budget: int, reveal: bool = False) -> tuple[list[dict], tuple[object, object] | None, int, bool]:
    """Boxes inside `clip`, the focus identity, and whether a reveal scrolled the page, examining at most `budget` matched nodes."""
    root = (await cdp.call('DOM.getDocument', depth=0)).get('root', {}).get('nodeId')
    if not isinstance(root, int):
        return [], None, budget, False
    active_nodes = set(await _search(cdp, ':focus'))
    matched: list[tuple[int, str]] = []
    seen: set[int] = set()
    for kind, selector in _SELECTORS:
        for node in await _search(cdp, selector):
            if isinstance(node, int) and node not in seen:
                seen.add(node)
                matched.append((node, kind))
    matched = matched[:budget]
    budget -= len(matched)
    # Boxes come in this document's viewport pixels, but the hit test takes document pixels, so each point
    # adds the document's scroll. A pane can report a larger size than the page shows (another pane on the
    # thread sized it last), so the clip also ends where this document's viewport does.
    scroll_x, scroll_y, clip = _scroll_and_clip(await cdp.call('Page.getLayoutMetrics'), clip)
    # Every box, then every in-view hit, goes out as one batch, so the whole document costs two round trips.
    models = await client.call_many(cdp.session_id, 'DOM.getBoxModel', [{'nodeId': node} for node, _kind in matched])
    in_view: list[tuple[int, str, float, float, float, float]] = []
    cut: dict[int, Rect] = {}
    for (node, kind), model in zip(matched, models):
        rect = _border(model)
        if rect is None:
            continue
        left, top = max(clip[0], rect['x']), max(clip[1], rect['y'])
        right = min(clip[2], rect['x'] + rect['width'])
        bottom = min(clip[3], rect['y'] + rect['height'])
        if right > left and bottom > top:
            in_view.append((node, kind, left, top, right, bottom))
            # Cut by the view, or so low that the pane could not leave its gap under it above the keyboard; only a field that
            # fits the view with that gap, so showing its bottom never pushes where the person tapped out past the top.
            low = bottom - top < rect['height'] - 0.5 or rect['y'] + rect['height'] + _FIELD_GAP > clip[3]
            if low and rect['height'] + _FIELD_GAP <= clip[3] - clip[1]:
                cut[node] = rect
    hits = await client.call_many(cdp.session_id, 'DOM.getNodeForLocation', [
        {'x': int(scroll_x + (left + right) / 2), 'y': int(scroll_y + (top + bottom) / 2), 'includeUserAgentShadowDOM': False}
        for _node, _kind, left, top, right, bottom in in_view])
    fields: list[dict] = []
    focused: tuple[object, object] | None = None
    scrolled = False
    for (node, kind, left, top, right, bottom), hit in zip(in_view, hits):
        if hit is None:
            continue
        hit_node = hit.get('nodeId')
        # An editable's centre usually lands on the child paragraph the caret sits in, so a hit
        # anywhere inside it is the field; other kinds must be the node the box belongs to.
        if hit_node != node and not (kind == 'editable' and _inside(cdp.parents, hit_node, node)):
            continue
        field = {'x': offset_x + left, 'y': offset_y + top, 'width': right - left, 'height': bottom - top, 'kind': kind}
        if node in active_nodes:
            focused = (hit.get('frameId'), hit.get('backendNodeId'))
            # Only a boolean leaves the host: the pane learns which box holds the focus, never an id.
            field['focused'] = True
            if reveal and node in cut:
                scrolled = await _scroll_into_view(cdp, node, cut[node], kind in _MULTI_LINE)
            elif kind in _MULTI_LINE:
                line = await _caret_line(cdp, hit.get('frameId'), node)
                if line is not None and line[1] > top and line[0] < bottom:
                    field['caret'] = {'top': offset_y + line[0], 'bottom': offset_y + line[1]}
        fields.append(field)
    return fields, focused, budget, scrolled


async def _scroll_into_view(cdp: browser_cdp_frames.Session, node: int, rect: Rect, multi_line: bool) -> bool:
    """Scroll `node` into its view with the keyboard gap below it, Chrome moving the page the least it can; False when refused."""
    target, x, y = node, 0.0, 0.0
    parent = cdp.parents.get(node) if multi_line else None
    if parent is not None:
        # A textarea scrolls its own lines, and Chrome clips the rect to that scroller before moving the page, which loses
        # the gap; the parent is asked to show the same rect instead, measured from its own border box.
        try:
            outer = _border(await cdp.call('DOM.getBoxModel', nodeId=parent))
        except BrowserSessionError:
            outer = None
        if outer is not None:
            target, x, y = parent, rect['x'] - outer['x'], rect['y'] - outer['y']
    try:
        await cdp.call('DOM.scrollIntoViewIfNeeded', nodeId=target,
                       rect={'x': x, 'y': y, 'width': rect['width'], 'height': rect['height'] + _FIELD_GAP})
    except BrowserSessionError:
        return False
    return True


async def _caret_line(cdp: browser_cdp_frames.Session, frame_id: object, node: int) -> tuple[float, float] | None:
    """The focused multi-line field's caret line (top, bottom) in its document's viewport pixels; None when unknown."""
    try:
        context = await browser_dom_hit.isolated_context(cdp, frame_id if isinstance(frame_id, str) else None)
        resolved = await cdp.call('DOM.resolveNode', nodeId=node, executionContextId=context)
        outcome = await cdp.call('Runtime.callFunctionOn', objectId=browser_dom_hit.remote_object_id(resolved),
                                 functionDeclaration=_CARET_LINE, returnByValue=True, silent=True)
    except BrowserSessionError:
        return None
    value = (outcome.get('result') or {}).get('value') if 'exceptionDetails' not in outcome else None
    if not isinstance(value, list) or len(value) != 2:
        return None
    line_top, line_bottom = value
    if not all(isinstance(edge, (int, float)) and not isinstance(edge, bool) and math.isfinite(edge) for edge in value) or line_bottom <= line_top:
        return None
    return float(line_top), float(line_bottom)
