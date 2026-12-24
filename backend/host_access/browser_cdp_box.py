"""The one reader of a node's box, shared by the password probe, the frame walk and the write paths."""
from __future__ import annotations

from host_access.browser_cdp_frames import PAGE_CHECK_FAILED, Session
from host_access.browser_session_state import BrowserSessionError, CdpCallError

Rect = dict[str, float]
# Chrome's reason when it lays out no box for a node. Any other failed read says nothing about the node.
_NO_BOX = "Could not compute box model."


async def box_model(cdp: Session, **node: object) -> dict | None:
    """Chrome's box model of a node, or None when it lays out no box for it (display: none or contents)."""
    try:
        return (await cdp.call("DOM.getBoxModel", **node)).get("model", {})
    except CdpCallError as exc:
        if exc.reason != _NO_BOX:
            raise
        return None


async def border_rect(cdp: Session, *, strict: bool = False, **node: object) -> Rect | None:
    """A node's border box in the viewport's CSS pixels, or None when it renders no box."""
    try:
        model = await box_model(cdp, **node)
        if model is None:
            return None
        border = model.get("border")
        if not isinstance(border, list) or len(border) < 8:
            raise BrowserSessionError(PAGE_CHECK_FAILED)
        x, y = border[0], border[1]
        return {"x": x, "y": y, "width": border[2] - x, "height": border[5] - y}
    except BrowserSessionError:
        if strict:
            raise
        return None
