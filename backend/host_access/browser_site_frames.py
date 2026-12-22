"""Find and blank one site's frames inside other sites' pages, for browser_site_clear.

A frame from another site runs in its own process, so Chrome lists it as its own "iframe" target and leaves it out
of the page's frame tree. Its address doesn't always name its site: a frame that moved itself to about:blank keeps
its site's saved data, and only its storage key still says whose it is. The same holds for a page the site opened
at about:blank.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Awaitable, Callable, Mapping
from urllib.parse import urlsplit

from host_access import browser_cdp
from host_access.browser_session_state import CdpCallError

# Chrome's exact words for a frame that has no storage key (a sandboxed frame, a failed load, a frame the clear
# blanked): it has no saved data and can read none. Any other refusal, or new words after a Chrome update, means
# the frame couldn't be read. test_browser_site_clear_frames_e2e pins the words on real Chrome.
NO_STORAGE = "Frame corresponds to an opaque origin and its storage key cannot be serialized"
# An empty page of no site. about:blank would not do: Chrome loads it in the frame's own process, so a frame whose
# script hangs never gets there and keeps its site (measured on Chrome 152); this address always gets a new process.
EMPTY_PAGE = "data:text/html,"

Call = Callable[..., Awaitable[dict]]


@dataclass(frozen=True)
class SiteFrame:
    target: str
    session: str
    storage_key: str | None  # None: the frame has no saved data
    origin: str | None  # the site's host the frame is on, whose own saved data the clear deletes too


def page_of(target_id: str, targets: list[dict]) -> str | None:
    """The page a frame target sits in, through any frames between them."""
    rows = {row["targetId"]: row for row in targets}
    row = rows.get(target_id)
    for _ in rows:
        if row is None or row["type"] == "page":
            break
        row = rows.get(row.get("parentId", ""))
    return row["targetId"] if row is not None and row["type"] == "page" else None


def names_a_site(url: object) -> bool:
    """Whether the address alone says whose document it is; for any other address its storage key does."""
    return isinstance(url, str) and urlsplit(url).scheme in ("http", "https")


async def storage_key(call: Call, session: str, frame: str) -> str | None:
    """Whose saved data the frame (or a page's main frame) uses; None when it has none. Raises when it can't be read."""
    try:
        key = (await call("Storage.getStorageKeyForFrame", session=session, frameId=frame)).get("storageKey")
    except CdpCallError as exc:
        if exc.reason != NO_STORAGE:
            raise
        return None
    if not isinstance(key, str):
        raise RuntimeError("frame storage key could not be read")
    return key


def key_origin(key: str) -> str:
    """"https://frame.example/^0https://page.example": the frame's own origin comes first."""
    return key.split("^")[0]


async def read(call: Call, target: dict, site_origin: Callable[[object], str | None]) -> SiteFrame | None:
    """The frame if it belongs to the site, else None. Raises when its site can't be read."""
    url = target.get("url")
    named = site_origin(url)
    if not named and names_a_site(url):
        return None  # a frame at an http address belongs to that address, here another site's
    target_id = target["targetId"]
    session = (await call("Target.attachToTarget", targetId=target_id, flatten=True)).get("sessionId")
    if not isinstance(session, str):
        raise RuntimeError("frame attachment failed")
    key = await storage_key(call, session, target_id)
    if key is None:
        return SiteFrame(target_id, session, None, named) if named else None
    origin = site_origin(key_origin(key))
    return SiteFrame(target_id, session, key, origin) if origin else None


def _loader(frame: object, target: str) -> str | None:
    """The document a frame report names, when the report is about this very frame."""
    return frame.get("loaderId") if isinstance(frame, dict) and frame.get("id") == target else None


async def blank(cdp: browser_cdp.CdpClient, frames: Mapping[str, SiteFrame], pages: Mapping[str, str]) -> set[str]:
    """Send each frame to an empty page, leaving the page around it as it is; return those that didn't get there.

    `frames` and `pages` (the session of the page around it) are keyed by frame target. Every frame is sent off before
    any is waited on, and all share one BROWSER_CALL_TIMEOUT, so a slow one holds up no other.

    Chrome answers a navigation before the old document is gone, or with an error while a strict page's rules turn
    the address into an error page. So a frame counts only once Chrome names this navigation's own document (its
    loader id) as the frame's: in a report that it navigated, or in its frame tree. A frame whose process hangs
    sends no report; its waiting tree request is answered by the new document.
    """
    waiting = set(frames)
    # Chrome reports a frame's "leave this page?" prompt only to a session that enabled Page first. The answer isn't
    # awaited: with another dialog already open on the page it doesn't come, and Chrome then doesn't ask.
    for session in dict.fromkeys(pages[target] for target in frames):
        await cdp.send("Page.enable", session_id=session)
    sent: dict[int, str] = {}
    trees: dict[int, str] = {}
    for target, frame in frames.items():
        await cdp.send("Page.enable", session_id=frame.session)
        sent[await cdp.send("Page.navigate", session_id=frame.session, url=EMPTY_PAGE, frameId=target)] = target
        trees[await cdp.send("Page.getFrameTree", session_id=frame.session)] = target
    sessions = {frame.session: target for target, frame in frames.items()}
    ours: dict[str, str] = {}
    seen: dict[str, set[str | None]] = {target: set() for target in frames}

    def note(message: dict) -> None:
        params, result = message.get("params") or {}, message.get("result") or {}
        if target := sent.get(message.get("id", 0)):
            if "error" in message:  # the frame went away meanwhile; the caller looks for the site again
                waiting.discard(target)
            elif isinstance(result.get("loaderId"), str):
                ours[target] = result["loaderId"]
        elif target := trees.get(message.get("id", 0)):
            seen[target].add(_loader((result.get("frameTree") or {}).get("frame"), target))
        elif message.get("method") == "Page.frameNavigated" and (target := sessions.get(message.get("sessionId", ""))):
            seen[target].add(_loader(params.get("frame"), target))
        elif message.get("method") == "Target.detachedFromTarget" and (target := sessions.get(params.get("sessionId", ""))):
            waiting.discard(target)
        waiting.difference_update([target for target in waiting if ours.get(target) in seen[target] - {None}])

    async def changed() -> None:
        while waiting:
            message = json.loads(await cdp.socket.recv())
            params = message.get("params") or {}
            if (message.get("method") == "Page.javascriptDialogOpening" and params.get("type") == "beforeunload"
                    and params.get("frameId") in waiting and message.get("sessionId") == pages[params["frameId"]]):
                # Only the prompt this blanking raised. Any other dialog is the page's own and is never answered.
                await cdp.send("Page.handleJavaScriptDialog", session_id=message["sessionId"], accept=True)
            note(message)

    try:
        await asyncio.wait_for(changed(), browser_cdp.BROWSER_CALL_TIMEOUT)
    except asyncio.TimeoutError:
        pass
    return waiting
