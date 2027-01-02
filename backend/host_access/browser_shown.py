"""Whether the person can see a sign-in field: the one shown test of the password step, the capture read and the fill.

A field's own box is not enough. A page can keep a password field laid out (a box, visibility visible, opacity 1)
inside a wrapper 0 px high with overflow hidden, so the person sees nothing of it. SHOWN also walks the field's
ancestors in the flat tree (through shadow roots and slots): any ancestor at opacity 0, or an ancestor's clip
(overflow other than visible, `clip`, or an inset `clip-path`) that leaves none of the field's box, means it isn't
shown. A scroll container (overflow auto or scroll) with room of its own clips nothing: the person can scroll to a
field in it. The page's own scroll position doesn't count, and no hit test is used, so a floating label over a
field leaves it shown. An ancestor that isn't the field's containing block (an absolutely or fixed-positioned
field escapes a static ancestor's overflow) doesn't clip it. Overflow clips only a block box, so an inline ancestor's
overflow is ignored, and an ancestor with no box at all (`display: contents`, such as a slot) is skipped whole.

SHOWN is JavaScript run only in an isolated world, so no page script can change the getters it calls, and it reads every
element through the prototypes' own methods and getters, so a form's control named like one (`parentElement`,
`getRootNode`, `clientHeight`) can't stand in for the form's own as the walk passes it. `Shown` runs
it on a node from Python through the session that reaches the node's document, and on each frame element above
that document in the same session; the fill's and the capture's own isolated-world scripts call SHOWN directly.
"""
from __future__ import annotations

from host_access import browser_cdp_frames
from host_access.browser_session_state import BrowserSessionError

_WORLD = "corsia-shown"

SHOWN = r"""(el => {
  const E = Element.prototype, N = Node.prototype, get = (proto, name) => Object.getOwnPropertyDescriptor(proto, name).get;
  const rectOf = node => E.getBoundingClientRect.call(node), rootOf = node => N.getRootNode.call(node);
  const parentOf = get(N, 'parentElement'), slotOf = get(E, 'assignedSlot'), hostOf = get(ShadowRoot.prototype, 'host');
  const [clientLeft, clientTop, clientWidth, clientHeight] = ['clientLeft', 'clientTop', 'clientWidth', 'clientHeight']
    .map(name => node => get(E, name).call(node));
  const box = rectOf(el), own = getComputedStyle(el);
  if (!(box.width > 0 && box.height > 0) || own.visibility !== 'visible' || own.display === 'none') return false;
  if (E.checkVisibility && !E.checkVisibility.call(el, {opacityProperty: true, visibilityProperty: true})) return false;
  let left = box.left, top = box.top, right = box.right, bottom = box.bottom;
  const cut = (l, t, r, b) => { left = Math.max(left, l); top = Math.max(top, t);
    right = Math.min(right, r); bottom = Math.min(bottom, b); };
  const length = (value, whole) => value.endsWith('%') ? parseFloat(value) * whole / 100 : parseFloat(value) || 0;
  const clips = (node, style) => {
    const area = rectOf(node);
    const rect = /^rect\((.*)\)$/.exec(style.clip || '');
    if (rect && ['absolute', 'fixed'].includes(style.position)) {
      const [t, r, b, l] = rect[1].split(/,\s*|\s+/).map(v => v === 'auto' ? null : parseFloat(v));
      cut(area.left + (l ?? 0), area.top + (t ?? 0), r === null ? Infinity : area.left + r,
          b === null ? Infinity : area.top + b);
    }
    const inset = /^inset\(([^)]*)\)/.exec(style.clipPath || '');
    if (inset) {
      const sides = inset[1].split(' round ')[0].trim().split(/\s+/);
      const [t, r = t, b = t, l = r] = sides;
      cut(area.left + length(l, area.width), area.top + length(t, area.height),
          area.right - length(r, area.width), area.bottom - length(b, area.height));
    }
  };
  clips(el, own);
  let node = el, position = own.position;
  for (;;) {
    const root = rootOf(node);
    node = slotOf.call(node) || parentOf.call(node) || (root instanceof ShadowRoot ? hostOf.call(root) : null);
    if (!node) break;
    const style = getComputedStyle(node);
    if (style.display === 'contents') continue;  // no box: it clips, fades and contains nothing
    if (parseFloat(style.opacity) === 0) return false;
    clips(node, style);
    // A fixed box escapes every ancestor's overflow; an absolute one escapes each static ancestor's.
    const contains = position === 'fixed' ? false : position === 'absolute' ? style.position !== 'static' : true;
    if (contains && style.display !== 'inline') {
      const area = rectOf(node), left0 = area.left + clientLeft(node), top0 = area.top + clientTop(node);
      const inner = [left0, top0, left0 + clientWidth(node), top0 + clientHeight(node)];
      const empty = clientWidth(node) <= 0 || clientHeight(node) <= 0;
      const hides = overflow => overflow === 'hidden' || overflow === 'clip'
        || (overflow === 'auto' || overflow === 'scroll') && empty;
      if (hides(style.overflowX)) cut(inner[0], -Infinity, inner[2], Infinity);
      if (hides(style.overflowY)) cut(-Infinity, inner[1], Infinity, inner[3]);
    }
    if (contains) position = style.position;
    if (!(right > left && bottom > top)) return false;
  }
  return right > left && bottom > top;
})"""

# SHOWN on `this`; null when `this` isn't an element of this world's document (another frame's node).
_ON_NODE = ("function () { if (!(this instanceof Element) "
            "|| Object.getOwnPropertyDescriptor(Node.prototype, 'ownerDocument').get.call(this) !== document) return null; "
            "return " + SHOWN + "(this); }")


class Shown:
    """The shown test for nodes reached through CDP sessions, keeping one isolated world per frame for one check."""

    def __init__(self) -> None:
        self._worlds: dict[tuple[int, str], int | None] = {}
        self._frames: dict[int, dict[str, str | None]] = {}
        self._around: dict[tuple[int, str], bool] = {}

    async def __call__(self, session: browser_cdp_frames.Session, node: int) -> bool:
        """Whether the node (a backendNodeId in the session's documents) and every frame element above it in the session
        are shown; False when it can't be checked. What is above the session's own first frame is the caller's to check."""
        try:
            for frame in await self._frame_parents(session):
                if (answer := await self._in_frame(session, frame, node)) is not None:
                    return answer and await self.around(session, frame)
        except BrowserSessionError:
            pass
        return False

    async def around(self, session: browser_cdp_frames.Session, frame: str) -> bool:
        """Whether every frame element above the frame in the session is shown, asked once a frame; False when it can't be
        checked."""
        if (id(session), frame) not in self._around:
            try:
                self._around[id(session), frame] = await self._elements_show(session, frame)
            except BrowserSessionError:
                self._around[id(session), frame] = False
        return self._around[id(session), frame]

    async def _elements_show(self, session: browser_cdp_frames.Session, frame: str) -> bool:
        parents = await self._frame_parents(session)
        if frame not in parents:
            return False
        if (parent := parents[frame]) is None:
            return True
        if not await self.around(session, parent):
            return False
        owner = (await session.call("DOM.getFrameOwner", frameId=frame)).get("backendNodeId")
        return isinstance(owner, int) and await self._in_frame(session, parent, owner) is True

    async def _in_frame(self, session: browser_cdp_frames.Session, frame: str, node: int) -> bool | None:
        """The node's own answer; None when it isn't in this frame's document."""
        context = await self._world(session, frame)
        return None if context is None else await _run(session, node, context)

    async def _frame_parents(self, session: browser_cdp_frames.Session) -> dict[str, str | None]:
        """The session's frames, its own first, each with the frame it is in (None for the first)."""
        if id(session) not in self._frames:
            tree = (await session.call("Page.getFrameTree")).get("frameTree") or {}
            found: dict[str, str | None] = {}
            pending: list[tuple[dict, str | None]] = [(tree, None)]
            while pending and len(found) <= browser_cdp_frames.FRAME_LIMIT:
                entry, parent = pending.pop(0)
                if not isinstance(frame := (entry.get("frame") or {}).get("id"), str):
                    continue
                found[frame] = parent
                pending.extend((child, frame) for child in entry.get("childFrames") or [] if isinstance(child, dict))
            self._frames[id(session)] = found
        return self._frames[id(session)]

    async def _world(self, session: browser_cdp_frames.Session, frame: str) -> int | None:
        if (id(session), frame) not in self._worlds:
            try:
                made = await session.call("Page.createIsolatedWorld", frameId=frame,
                                          worldName=browser_cdp_frames.world_name(_WORLD, frame), grantUniveralAccess=False)
                context = made.get("executionContextId")
                self._worlds[id(session), frame] = context if isinstance(context, int) else None
            except BrowserSessionError:  # another process renders this frame; its own session reaches it
                self._worlds[id(session), frame] = None
        return self._worlds[id(session), frame]


async def _run(session: browser_cdp_frames.Session, node: int, context: int) -> bool | None:
    try:
        resolved = await session.call("DOM.resolveNode", backendNodeId=node, executionContextId=context)
    except BrowserSessionError:
        return None  # not a node of this frame's document
    object_id = (resolved.get("object") or {}).get("objectId")
    if not isinstance(object_id, str):
        return None
    outcome = await session.call("Runtime.callFunctionOn", objectId=object_id, functionDeclaration=_ON_NODE,
                                 returnByValue=True, silent=True)
    value = (outcome.get("result") or {}).get("value") if "exceptionDetails" not in outcome else None
    return value if isinstance(value, bool) else None
