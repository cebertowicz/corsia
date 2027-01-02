"""Every frame a saved-login read or fill can reach: in the page's own process, and in its out-of-process frames.

A sign-in form often sits in a frame served by another site (an identity provider's frame). Chrome runs a frame of
another site in its own renderer, so the page's own session never reaches its document; it is reached through its
own flattened child session, as the password probe reaches it (browser_cdp_frames). Each `Frame` here carries the
session that reaches it, its id, its security origin, whether it is the page's top frame, and whether every frame
element above it shows (browser_shown's test, so a frame inside a clipped wrapper doesn't). Only identities and
origins are read here, never page content.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from host_access import browser_cdp_frames, browser_shown
from host_access.browser_session_state import BrowserSessionError


@dataclass(frozen=True)
class Frame:
    """One frame and the session whose isolated worlds can reach it."""

    session: browser_cdp_frames.Session = field(repr=False, compare=False)
    id: str
    origin: str
    top: bool
    shown: bool


async def _nothing(_session: browser_cdp_frames.Session) -> set[int]:
    return set()


async def documents(page: browser_cdp_frames.Page) -> browser_cdp_frames.Documents:
    """Each document's session by the probe's key (None: the top document), with whether its frame chain shows."""
    return (await browser_cdp_frames.search_page(page, _nothing, browser_shown.Shown()))[1]


async def page_frames(page: browser_cdp_frames.Page) -> list[Frame]:
    """Every frame in the page and its out-of-process frames, top first, each listed under each session holding it.

    A session's frame tree can name a frame another process renders; an isolated world can't be made for it
    there, so a caller skips it in that session and reaches it in its own.
    """
    frames: list[Frame] = []
    shows = browser_shown.Shown()
    for document, (session, shown) in (await documents(page)).items():
        frames.extend(await session_frames(session, shows, top=document is None, shown=shown))
    return frames


async def session_frames(session: browser_cdp_frames.Session, shows: browser_shown.Shown, *,
                         top: bool, shown: bool) -> list[Frame]:
    """The frames in one session's frame tree, its own document first. A frame inside it shows while the document does
    (`shown`) and every frame element between them passes the shown test (`shows`)."""
    tree = (await session.call("Page.getFrameTree")).get("frameTree") or {}
    found: list[Frame] = []
    pending: list[tuple[dict, bool]] = [(tree, True)]
    while pending:
        node, root = pending.pop(0)
        frame = node.get("frame") or {}
        if not isinstance(frame.get("id"), str):
            continue
        found.append(Frame(session, frame["id"], str(frame.get("securityOrigin") or ""), top and root,
                           shown and (root or await shows.around(session, frame["id"]))))
        if len(found) > browser_cdp_frames.FRAME_LIMIT:
            raise BrowserSessionError(browser_cdp_frames.PAGE_CHECK_FAILED)
        pending.extend((child, False) for child in node.get("childFrames") or [] if isinstance(child, dict))
    return found
