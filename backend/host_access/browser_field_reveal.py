"""Ease a tapped field into view above the phone keyboard, and run our own scripts on a field, without reading its text."""
from __future__ import annotations

import logging
import math
from typing import Literal

from host_access import browser_cdp_frames, browser_dom_hit
from host_access.browser_cdp_box import Rect
from host_access.browser_session_state import BrowserSessionError

log = logging.getLogger(__name__)

# The room the pane leaves between a raised field and the phone keyboard's top edge (FIELD_GAP in browserPaneGeometry.ts).
# A phone pane asks the page for its own size, so a page pixel is a pane pixel.
FIELD_GAP = 8
# How long a reveal's scroll takes, by mode: 'smooth' is --dur-drawer on --ease-material (cubic-bezier(0.4, 0, 0.2, 1)), the
# ease-in-out shape of a native smooth scroll at a fixed length, under motion.md's 400 ms for a scroll to a target. Chrome's own
# smooth scroll is not used: on Chrome for Testing 152 a 30 px scroll landed in one frame and a 300 px one took up to 460 ms.
# 'instant' is for a viewer who asked for reduced motion: their pane hides the move inside its crossfade.
REVEAL_MS = {'smooth': 320, 'instant': 0}
# REVEAL's fallback: it lands a reveal whose page drew nothing (Chrome pauses animation frames on a hidden page) 250 ms
# past `duration`. Derived, not measured: the reveal is designed for a host drawing at 30 frames a second or better
# (33 ms a frame; see REVEAL below), and a drawing page ends the reveal itself within a frame or two past `duration`; 250 ms is about
# seven such frames, so only a page that has stopped drawing reaches it, and it stays under a quarter second of stillness.
REVEAL_FALLBACK_MS = 250
REVEAL_SECONDS = (REVEAL_MS['smooth'] + REVEAL_FALLBACK_MS) / 1000  # The longest a smooth reveal eases: its length, plus the fallback.
# How far a field may sit from where the read saw it and still be revealed by REVEAL. Derived: the read's box
# (DOM.getBoxModel) and REVEAL's own getBoundingClientRect can differ by rounding of fractional layout positions, up to a
# pixel; 1.5 px allows that with half a pixel to spare. Drift within it costs nothing, since REVEAL scrolls from the live
# position it measures; beyond it the field has moved since the read, and the caller falls back to Chrome's own reveal.
AT_TOLERANCE = 1.5
# Run on a field, or on the frame element holding one, in a world of ours. From its parent outwards, across same-origin frames,
# each scroller moves the least that shows [top + spanTop, top + spanBottom] of this element (top: its border top) inside it,
# the outermost document's own view cut to [viewTop, viewBottom]; starting at the parent leaves a field's own lines where they
# are. Every scroller is measured at its end, put back, then eased there together over `duration` ms, no drawn frame moving
# more than a third of the way: at 30 frames a second the curve never moves that much, and a host drawing late shows three
# steps, not a jump, running at most a frame or two past `duration`. A page that draws nothing lands at `duration` + 250 ms.
# A wheel or a press stops it where it is. Returns as the ease starts [moved, left]: how far the element moves up, and how far it
# still has to go with every scroller at its end (0 when shown). Null, moving nothing, when it is not at `expect`. Reads no text.
REVEAL = r"""function (spanTop, spanBottom, viewTop, viewBottom, expect, duration, tolerance, fallback) {
  const el = this, px = (value) => Number.parseFloat(value) || 0, root = (doc) => doc.scrollingElement || doc.documentElement;
  const offset = (doc) => { const frame = doc.defaultView.frameElement; if (!frame) return 0; const style = frame.ownerDocument.defaultView.getComputedStyle(frame); return frame.getBoundingClientRect().top + frame.clientTop + px(style.paddingTop) + offset(frame.ownerDocument); };
  const top = (node) => node.getBoundingClientRect().top + offset(node.ownerDocument);
  const start = top(el);
  if (!(Math.abs(start - expect) <= tolerance)) return null;
  let low = start + spanTop, high = start + spanBottom, at = start, bounds = [viewTop, viewBottom];
  const need = (edge, end) => low < edge ? low - edge : high > end ? Math.min(high - end, low - edge) : 0;
  const up = (box) => box === root(box.ownerDocument) ? (box.ownerDocument.defaultView.frameElement || {}).parentElement || null : box.parentElement || box.getRootNode().host || null;
  const edges = (box) => {
    const doc = box.ownerDocument, view = doc.defaultView, base = offset(doc);
    if (box !== root(doc)) { const rect = box.getBoundingClientRect(); return [base + rect.top + box.clientTop, base + rect.top + box.clientTop + box.clientHeight]; }
    const height = view.visualViewport ? view.visualViewport.height : view.innerHeight;
    if (view.frameElement) return [base, base + height];
    bounds = [Math.max(viewTop, 0), Math.min(viewBottom, height)];
    return bounds;
  };
  const moves = [];
  for (let box = up(el); box; box = up(box)) {
    const style = box.ownerDocument.defaultView.getComputedStyle(box);
    if (box !== root(box.ownerDocument) && !(/^(auto|scroll|overlay)$/.test(style.overflowY) && box.scrollHeight > box.clientHeight)) continue;
    const [edge, end] = edges(box), delta = need(edge, end), from = box.scrollTop;
    if (!delta) continue;
    box.scrollTo({ top: from + delta, behavior: 'instant' });
    if (box.scrollTop === from) continue;
    const now = top(el);
    low += now - at; high += now - at; at = now;
    moves.push([box, from, box.scrollTop]);
  }
  const result = [start - at, need(bounds[0], bounds[1])];
  for (const [box, from] of moves.slice().reverse()) box.scrollTo({ top: from, behavior: 'instant' });
  const place = (share) => { for (const [box, from, to] of moves) box.scrollTo({ top: from + (to - from) * share, behavior: 'instant' }); };
  if (!moves.length || !(duration > 0)) { place(1); return result; }
  const ease = (share) => { let lo = 0, hi = 1; for (let i = 0; i < 24; i++) { const t = (lo + hi) / 2; if (1.2 * t * (1 - t) * (1 - t) + 0.6 * t * t * (1 - t) + t * t * t < share) lo = t; else hi = t; } const t = (lo + hi) / 2; return 3 * t * t * (1 - t) + t * t * t; };
  const view = el.ownerDocument.defaultView, views = new Set(moves.map(([box]) => box.ownerDocument.defaultView).concat([view]));
  const begun = view.performance.now();
  let done = false, timer = 0, shown = 0;
  const finish = (share) => {
    if (done) return;
    done = true;
    if (share !== null) place(share);
    for (const each of views) { each.removeEventListener('wheel', stop, true); each.removeEventListener('pointerdown', stop, true); }
    view.clearTimeout(timer);
  };
  const stop = () => finish(null);
  const step = (now) => {
    if (done) return;
    const time = Math.max(0, (now - begun) / duration);
    shown = Math.min(time >= 1 ? 1 : ease(time), shown + 1 / 3);
    if (shown >= 1) { finish(1); return; }
    place(shown);
    view.requestAnimationFrame(step);
  };
  for (const each of views) { each.addEventListener('wheel', stop, { capture: true, passive: true }); each.addEventListener('pointerdown', stop, { capture: true, passive: true }); }
  timer = view.setTimeout(() => finish(1), duration + fallback);
  view.requestAnimationFrame(step);
  return result;
}"""


def border(model: dict | None) -> Rect | None:
    """A batched DOM.getBoxModel reply as border_rect reads one; None when the node renders no box."""
    border = (model or {}).get('model', {}).get('border')
    if not isinstance(border, list) or len(border) < 8:
        return None
    x, y = border[0], border[1]
    return {'x': x, 'y': y, 'width': border[2] - x, 'height': border[5] - y}


async def show(cdp: browser_cdp_frames.Session, frame_id: object, node: int, rect: Rect, clip: tuple[float, float, float, float],
                multi_line: bool, mode: Literal['smooth', 'instant']) -> tuple[float | None, tuple[float, float] | None]:
    """Scroll the focused field `node` into `clip` with the keyboard gap below it: how far it moves up (None when Chrome's
    own reveal moved it, by an amount only a new read tells), and the span (top, height) still to show in this document's
    view when its scrollers fell short. A field that is not where the read saw it, or a page the eased scroll can't run
    in, falls back to Chrome's own reveal, which lands at once.
    """
    outcome = await ease_into_view(cdp, frame_id, {'nodeId': node}, rect['y'], (0, rect['height'] + FIELD_GAP), clip, mode)
    if outcome is None:
        return (None if await _jump_into_view(cdp, node, rect, multi_line) else 0.0), None
    moved, left = outcome
    return moved, (rect['y'] - moved, rect['height'] + FIELD_GAP) if left else None


async def ease_into_view(cdp: browser_cdp_frames.Session, frame_id: object, node: dict, expect: float, span: tuple[float, float],
                  clip: tuple[float, float, float, float], mode: Literal['smooth', 'instant']) -> tuple[float, float] | None:
    """Run REVEAL on `node`: (moved, left), or None when it did not run."""
    value = await run_on(cdp, frame_id, node, REVEAL, span[0], span[1], clip[1], clip[3], expect, REVEAL_MS[mode],
                          AT_TOLERANCE, REVEAL_FALLBACK_MS)
    if not isinstance(value, list) or len(value) != 2 or not all(finite(each) for each in value):
        return None
    return float(value[0]), float(value[1])


async def _jump_into_view(cdp: browser_cdp_frames.Session, node: int, rect: Rect, multi_line: bool) -> bool:
    """Scroll `node` into its view with the keyboard gap below it, Chrome moving the page the least it can; False when refused."""
    target, x, y = node, 0.0, 0.0
    parent = cdp.parents.get(node) if multi_line else None
    if parent is not None:
        # A textarea scrolls its own lines, and Chrome clips the rect to that scroller before moving the page, which loses
        # the gap; the parent is asked to show the same rect instead, measured from its own border box.
        try:
            outer = border(await cdp.call('DOM.getBoxModel', nodeId=parent))
        except BrowserSessionError:
            outer = None
        if outer is not None:
            target, x, y = parent, rect['x'] - outer['x'], rect['y'] - outer['y']
    try:
        await cdp.call('DOM.scrollIntoViewIfNeeded', nodeId=target,
                       rect={'x': x, 'y': y, 'width': rect['width'], 'height': rect['height'] + FIELD_GAP})
    except BrowserSessionError:
        # The field stays where it is, cut off; recorded so a refusal isn't mistaken for a field already in view.
        log.warning("tapped field could not be scrolled into view: the page refused")
        return False
    return True


async def run_on(cdp: browser_cdp_frames.Session, frame_id: object, node: dict, declaration: str, *args: float) -> object:
    """Run `declaration` on `node` (nodeId or backendNodeId) in a world of ours in its frame, waiting for a promise it
    returns: its value, or None when it failed. A failure is logged, by kind only, so it isn't read as the script's own
    null (a field that moved); neither the page's text nor the exception's message reaches the log."""
    try:
        context = await browser_dom_hit.isolated_context(cdp, frame_id if isinstance(frame_id, str) else None)
        resolved = await cdp.call('DOM.resolveNode', executionContextId=context, **node)
        outcome = await cdp.call('Runtime.callFunctionOn', objectId=browser_dom_hit.remote_object_id(resolved), functionDeclaration=declaration,
                                 arguments=[{'value': arg} for arg in args], returnByValue=True, awaitPromise=True, silent=True)
    except BrowserSessionError:
        log.warning("tapped field script could not run: the page refused the call")
        return None
    if 'exceptionDetails' in outcome:
        details = outcome.get('exceptionDetails') or {}
        kind = (details.get('exception') or {}).get('className')
        log.warning("tapped field script threw %s at line %s", kind if isinstance(kind, str) else 'an exception',
                    details.get('lineNumber') if isinstance(details.get('lineNumber'), int) else '?')
        return None
    return (outcome.get('result') or {}).get('value')


def finite(value: object) -> bool:
    """Whether `value` is a real, finite number (not a bool), as a script's reply must be before it is used."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
