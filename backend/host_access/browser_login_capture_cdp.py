"""CDP helpers for the saved-login capture's isolated page reads."""
from __future__ import annotations

from typing import Callable

from host_access import browser_cdp_frames, browser_login_frames
from host_access.browser_cdp import CdpClient, protocol_int
from host_access.browser_shown import SHOWN, Shown
from host_access.browser_session_state import BrowserSessionError


# The isolated-world read of a password field and a username beside it, as [typed, username]; null when the node
# isn't an input of this world's document, and two empty strings when the field isn't shown (browser_shown).
# Username: an autocomplete~=username input in the field's form (or the document), else a type=email one, else the
# last shown text, email or tel input before the field.
READ_LOGIN = """function() {
  if (!(this instanceof HTMLInputElement) || this.ownerDocument !== document) return null;
  const field = this, shows = """ + SHOWN + """;
  if (!shows(field)) return ['', ''];
  const inputs = Array.from((field.form || document).querySelectorAll('input')).filter(el => el !== field);
  const tokens = el => (el.getAttribute('autocomplete') || '').toLowerCase().split(/\\s+/);
  const before = inputs.filter(el => ['text', 'email', 'tel'].includes(el.type) && shows(el)
    && (el.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING));
  const account = inputs.find(el => tokens(el).includes('username'))
    || inputs.find(el => el.type === 'email') || before[before.length - 1];
  return [field.value, account ? account.value : ''];
}"""
# The isolated-world read of a username the person filled in: the focused input, else one in the focused
# element's form, that is type=email or autocomplete~=username/email and not empty; null otherwise.
READ_ACCOUNT = """(() => {
  const tokens = el => (el.getAttribute('autocomplete') || '').toLowerCase().split(/\\s+/);
  const named = el => el instanceof HTMLInputElement && el.value !== ''
    && (el.type === 'email' || tokens(el).includes('username') || tokens(el).includes('email'));
  const active = document.activeElement;
  if (named(active)) return active.value;
  const found = active && active.form ? Array.from(active.form.elements).find(named) : undefined;
  return found ? found.value : null;
})()"""


async def frame_tree(cdp: browser_cdp_frames.Session) -> tuple[str, list[tuple[str, str]]]:
    """The main document's loader and reachable frame ids with their security origins."""
    tree = (await cdp.call("Page.getFrameTree")).get("frameTree") or {}
    loader = (tree.get("frame") or {}).get("loaderId")
    frames: list[tuple[str, str]] = []
    pending = [tree]
    while pending and len(frames) < browser_cdp_frames.FRAME_LIMIT:
        node = pending.pop(0)
        frame = node.get("frame") or {}
        if isinstance(frame.get("id"), str):
            frames.append((frame["id"], str(frame.get("securityOrigin") or "")))
        pending.extend(child for child in node.get("childFrames") or [] if isinstance(child, dict))
    return (loader if isinstance(loader, str) else ""), frames


Secure = Callable[[str], bool]


async def read_login(cdp: CdpClient, nodes: frozenset[int], frames: list[tuple[str, str]], name: str,
                     secure: Secure) -> tuple[str, str, str] | None:
    """(site, username, typed) from the step's shown fields, in the top document or any frame inside it.

    A field in a frame of another site is read through that frame's own session. A field in any frame is read only while
    every frame element above it shows; the site is the security origin of the frame holding the field, never the page's.
    A frame that isn't https (`secure`) is skipped. Two filled fields holding different values (a change-password form)
    make no offer.
    """
    sessions: dict[int | None, tuple[browser_cdp_frames.Session, list[tuple[str, str]]] | None] = {None: (cdp, frames)}
    worlds: dict[tuple[int | None, str], int | None] = {}
    found: list[tuple[str, str, str]] = []
    shows = Shown()
    for key in sorted(nodes):
        document, node = browser_cdp_frames.split_key(key)
        if document not in sessions:
            sessions.update(await _frame_documents(cdp))
            sessions.setdefault(document, None)  # a document no longer in the page: its frame navigated
        if (reach := sessions.get(document)) is None:
            continue
        session, candidates = reach
        for frame_id, origin in candidates:
            if not secure(origin):
                continue
            if (document, frame_id) not in worlds:
                worlds[document, frame_id] = await world(session, frame_id, name)
            read = await call_on(session, node, worlds[document, frame_id], READ_LOGIN)
            if read is not None:
                if read[0] and await shows(session, node):
                    found.append((origin, read[1], read[0]))
                break
    await browser_cdp_frames.hear_crash(cdp)  # Fails if a frame skipped above had crashed.
    if len({entry[2] for entry in found}) != 1:
        return None
    return found[0]


async def read_account(cdp: CdpClient, frames: list[tuple[str, str]], name: str,
                       secure: Secure) -> tuple[str, str] | None:
    """(site, username) the person filled in on a page with no password step, from the first frame holding one:
    the page's own frames first, then each showing frame of another site through its own session."""
    if (account := await _account_in(cdp, frames, name, secure)) is None:
        for reach in (await _frame_documents(cdp)).values():
            if reach is not None and (account := await _account_in(*reach, name, secure)) is not None:
                break
    await browser_cdp_frames.hear_crash(cdp)  # Fails if a frame skipped above had crashed.
    return account


async def _account_in(session: browser_cdp_frames.Session, frames: list[tuple[str, str]], name: str,
                      secure: Secure) -> tuple[str, str] | None:
    for frame_id, origin in frames:
        if not secure(origin) or (context := await world(session, frame_id, name)) is None:
            continue
        try:
            outcome = await session.call("Runtime.evaluate", expression=READ_ACCOUNT, contextId=context,
                                         returnByValue=True, silent=True)
        except BrowserSessionError:
            continue
        value = (outcome.get("result") or {}).get("value") if "exceptionDetails" not in outcome else None
        if isinstance(value, str) and value:
            return origin, value
    return None


async def _frame_documents(cdp: CdpClient) -> dict[int | None, tuple[browser_cdp_frames.Session,
                                                                     list[tuple[str, str]]] | None]:
    """Each out-of-process document by the probe's key, with its session and frames; None when it doesn't show."""
    found: dict[int | None, tuple[browser_cdp_frames.Session, list[tuple[str, str]]] | None] = {}
    try:
        for document, (session, shown) in (await browser_login_frames.documents(cdp)).items():
            if document is not None:
                found[document] = (session, (await frame_tree(session))[1]) if shown else None
    except BrowserSessionError:
        pass  # the frames couldn't be checked: those not read yet are skipped
    return found


async def world(cdp: browser_cdp_frames.Session, frame_id: str, name: str) -> int | None:
    """A fresh isolated world in the frame, or None if this target cannot reach it."""
    try:
        result = await cdp.call("Page.createIsolatedWorld", frameId=frame_id,
                                worldName=browser_cdp_frames.world_name(name, frame_id), grantUniveralAccess=False)
        return protocol_int(result.get("executionContextId"))
    except BrowserSessionError:
        return None


async def call_on(cdp: browser_cdp_frames.Session, node: int, context: int | None, declaration: str) -> tuple[str, str] | None:
    """Read the node in its isolated world; None if it is not in that document."""
    if context is None:
        return None
    try:
        resolved = await cdp.call("DOM.resolveNode", backendNodeId=node, executionContextId=context)
        object_id = (resolved.get("object") or {}).get("objectId")
        if not isinstance(object_id, str):
            return None
        outcome = await cdp.call("Runtime.callFunctionOn", objectId=object_id, functionDeclaration=declaration,
                                 returnByValue=True, silent=True)
    except BrowserSessionError:
        return None
    value = (outcome.get("result") or {}).get("value") if "exceptionDetails" not in outcome else None
    if isinstance(value, list) and len(value) == 2 and all(isinstance(item, str) for item in value):
        return value[0], value[1]
    return None
